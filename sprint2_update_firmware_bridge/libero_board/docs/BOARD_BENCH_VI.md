# Ngày có board: đo VENTUNO Q trong ~20 phút

Mục tiêu: thay các con số **đang giả định** trong contract v1.1 bằng **số đo thật**, và chạy thử firmware `franka_mcu` trên
STM32 thật lần đầu. Mọi kết quả tự lưu vào `docs/evidence/board-bench-<thời-gian>/` làm evidence cho SO101-19 / SO101-4.

## Chuẩn bị (làm trước, không cần board)

```bash
cd /mnt/c/RobotArm/libero_board
bash run_wsl.sh test                                                     # 45 test + 54 kiểm tra firmware
source ~/libero/bin/activate && python board_bench/board_bench.py all --rehearsal   # chạy thử toàn bộ quy trình
```

Rehearsal dùng laptop làm "board" và MCU giả; kết quả nằm ở `runtime/bench-rehearsal/`, **không** phải evidence.

## Trên board (theo thứ tự)

Cắm board bằng cáp USB-C có truyền dữ liệu, mở App Lab, đợi board khởi động xong. Trong WSL:

```bash
cd /mnt/c/RobotArm/libero_board && source ~/libero/bin/activate
python board_bench/board_bench.py all          # ① kiểm kê  ② đo USB-C  ③ chép app "Libero Bench" lên board
```

④ Trong **App Lab**: chọn app **Libero Bench** → bấm **Run**. App Lab biên dịch và nạp sketch đo lên STM32, rồi chạy
phần Python. Đợi console in `BENCH_DONE` (khoảng 30 giây).

```bash
python board_bench/board_bench.py pull-bench   # ⑤ lấy kết quả về
python board_bench/board_bench.py report       # ⑥ SUMMARY.md: bảng so số đo với giả định
```

⑦ Nạp lại firmware chính khi cần: app Libero Bench đã chứa `franka_mcu` nên vẫn dùng được, nhưng nó có thêm các RPC đo.
Muốn dùng bản sạch thì tạo app từ `fw/sketch/`.

Muốn đo observation thật (ảnh từ LIBERO) ở bước ②, chạy server trước ở terminal khác: `bash run_wsl.sh server`.

## Đo gì, và kết quả quyết định gì

| Đo | Lấy ở | Nếu kết quả xấu |
|---|---|---|
| Model nhóm AI đã đẩy lên (đường dẫn, .onnx/.safetensors), venv, onnxruntime + QNN, torch, lerobot, RAM, đĩa | `inventory.txt` | trả lời trước phần lớn câu hỏi gửi nhóm AI |
| Gói Bridge lớn nhất (số int32 cỡ 5 byte) | `bridge.json` → `size_sweep` | < 34 số: **phải giảm** `MAX_POINTS_PER_PART` (firmware + `mcu_link.py`) |
| Độ trễ RPC (3 số và 34 số), số lần gọi/giây | `bridge.json` → `latency`, `throughput` | p95 > 25 ms hoặc < 40 lần/s: đổi PULL sang lấy nhiều điểm mỗi lần |
| Firmware thật: OPEN, chặn chunk sai (mã 13), 30 điểm đúng thứ tự, khoảng cách 50 ms, HOLD `OUTBOX_OVERFLOW` khi IQ8 ngừng kéo | `bridge.json` → `franka` | sai bất kỳ mục nào: firmware có lỗi trên phần cứng; dừng lại xem log |
| Trễ từ lúc điểm đến hạn tới lúc IQ8 nhận | `franka.stream.lateness_ms` | gần 300 ms: nguy cơ outbox đầy → tăng `OUTBOX_CAPACITY` |
| USB-C: RTT, tốc độ tải 50–500 KB, observation PNG/JPEG thật | `usb.json` | PNG > 150 ms: dùng `--encoding jpeg` |
| Lệch đồng hồ laptop ↔ board và MCU ↔ IQ8 | `usb.json` → `clock`, `bridge.json` → `clock` | dùng để tính độ trễ end-to-end |

## Đã biết trước từ mã nguồn thư viện (25/11)

- Bộ đệm một request RPC của RPClite là **256 byte** (`DECODER_BUFFER_SIZE 1024 / 4`). Gói PART 4 điểm lớn nhất khoảng
  195 byte, vừa nhưng không dư nhiều; bước đo kích thước gói sẽ xác nhận.
- Giới hạn `MSGPACK_MAX_ARRAY_SIZE 8` của MsgPack **không** áp dụng: Zephyr có libstdc++ nên mảng là `std::vector`
  (prototype 05/11 cũng dùng `std::vector<int32_t>` và chạy được).
- Bridge **hai chiều** (MCU có `Bridge.call`/`Bridge.notify`), nhưng thư viện cảnh báo gọi Bridge từ trong callback RPC
  có thể deadlock. Vì vậy firmware giữ thiết kế IQ8 kéo (PULL), MCU không tự gọi lên.

## Không biên dịch được firmware trên laptop

App Lab trên laptop có sẵn `arduino-cli` và core `arduino:zephyr` (FQBN `arduino:zephyr:ventunoq`), nhưng Windows chặn
trình biên dịch `cc1plus.exe` với thông báo *"An Application Control policy has blocked this file"*. Đây là thiết lập
bảo mật của máy (Smart App Control / chính sách kiểm soát ứng dụng). Bước ④ biên dịch qua App Lab khi bấm Run; nếu
App Lab cũng bị chặn, cần người quản lý máy cho phép toolchain của Arduino hoặc biên dịch trên máy khác.

## Lỗi thường gặp

| Hiện tượng | Cách sửa |
|---|---|
| `không tìm thấy adb.exe` | Mở App Lab một lần, hoặc `--adb /mnt/c/.../adb.exe` |
| `Chưa thấy board qua USB-C` | Cáp chỉ sạc; đổi cáp có truyền dữ liệu, đợi board khởi động |
| `Cổng tcp:18000 ... trỏ chỗ khác` | Board mode cũ còn giữ reverse: `adb reverse --remove-all` |
| `host_probe không in PROBE_RESULT` | Thử `--board-python /home/arduino/onnx-qnn-experiment/venv/bin/python` |
| `pull-bench`: chưa có kết quả | Chưa bấm Run, hoặc console chưa in `BENCH_DONE`; xem lỗi `BENCH_FAILED` trong console App Lab |
