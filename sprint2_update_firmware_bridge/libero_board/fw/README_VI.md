# Firmware STM32H5F5 — `franka_mcu` (contract franka_ee_v1, v1.1)

```
fw/
├── sketch/                 ← thư mục sketch cho App Lab (nạp lên STM32)
│   ├── franka_mcu.h/.cpp   lõi: kiểm tra lệnh, hàng đợi 2 chunk, nhịp 20 Hz, outbox, watchdog
│   ├── sketch.ino          lớp mỏng: Bridge.provide("franka_mcu_v1") + loop() gọi tick() mỗi 2 ms
│   └── sketch.yaml         arduino:zephyr, Arduino_RouterBridge 0.4.4, Arduino_RPClite 0.3.0 (bộ đã chạy ngày 05/11; có sẵn trên board)
└── host/                   ← chạy trên laptop (WSL)
    ├── test_franka_mcu.cpp 54 kiểm tra C++
    ├── c_api.cpp           API C để Python gọi (MCU giả)
    └── build.sh            biên dịch test + libfranka_mcu.so
```

**Một mã nguồn, hai nơi chạy.** `franka_mcu.cpp` là C++17 thuần: không cấp phát động, không exception, không
Arduino/Zephyr. Cùng file này vừa được nạp lên STM32, vừa được biên dịch trên laptop để test, và làm "MCU giả"
(`mcu_link.FakeMcu`) trong chuỗi chạy với LIBERO. Vì vậy những gì đã kiểm chứng trên laptop là logic của chính firmware.

## Chạy test trên laptop

```bash
cd /mnt/c/RobotArm/libero_board
bash fw/host/build.sh          # -> franka_mcu host tests: 54 checks, 0 failed
bash run_wsl.sh test           # build + toàn bộ test Python (45)
```

## Firmware làm gì

| Việc | Chi tiết |
|---|---|
| Nhận chunk | BEGIN → PART (≤ 4 điểm/gói, đúng thứ tự) → COMMIT; gói lệch thứ tự thì bỏ cả chunk |
| Kiểm tra (all-or-nothing) | CRC-32, ‖axis-angle‖ ≤ π, gripper, vùng làm việc theo gốc robot, tầm với, bước nhảy điểm đầu và giữa các điểm; giới hạn giống `contract.DEFAULT_LIMITS` (có test so khớp) |
| Hàng đợi | 2 chunk; chunk sau nối liền chunk trước, không nghỉ nhịp |
| Nhịp | tự phát 1 điểm mỗi 50 ms theo `k_uptime` vào outbox (6 chỗ); `mcu_ms` là thời điểm đến hạn |
| An toàn | quá 2 s không có request hợp lệ → HOLD; outbox đầy (IQ8 không kéo kịp) → HOLD; ABORT → HOLD; heartbeat muộn không bỏ HOLD; chỉ OPEN/RESUME mới về READY |
| Không làm | không điều khiển motor/servo; đây là bộ giám sát lệnh cho simulation |

Bộ nhớ dùng khoảng 5,5 KB RAM (2 chunk + bộ lắp ráp + outbox). STM32H5F5 có 640 KB.

## Đã chạy trên STM32 thật (26/11/2026)

App Lab biên dịch và nạp sketch đo `board_bench/bench_app` (chứa chính `franka_mcu.cpp`, `Bridge.provide` với
`std::vector<int32_t>`, RouterBridge 0.4.4). Kết quả (`docs/evidence/board-bench-20261126-023543/`):

- OPEN đúng; chunk nhảy 30 cm bị chặn với mã 13 `STEP_TOO_LARGE`.
- 30/30 điểm đúng thứ tự (lịch đặt 50 ms); IQ8 nhận các điểm cách nhau median 50,3 ms (45,0–53,3), trễ median 6,4 ms, max 8,9 ms sau hạn.
- IQ8 ngừng kéo 0,8 s → MCU HOLD `OUTBOX_OVERFLOW`.
- Gói Bridge tối đa 41 số int32 (48 bị từ chối) → giữ 4 điểm/PART; một lần gọi RPC ~3,7 ms; 230 lần gọi/giây.

## Còn lại

1. Trên laptop vẫn không biên dịch được (Windows Application Control chặn `cc1plus.exe`); biên dịch qua App Lab.
2. Trên IQ8: app App Lab chạy runner + `McuGateway` với `Bridge.call("franka_mcu_v1", request)` thay `FakeMcu.call`.
3. Chưa đo stack của callback RPC; chưa chạy lâu (hàng trăm chunk) trên phần cứng.
