# Runner IQ8 trên VENTUNO Q thật — các lượt chạy ngày 26/11/2026

Chuỗi: **X-VLA LIBERO W8A16 trên NPU Hexagon (IQ8) → firmware `franka_mcu` trên STM32H5F5 → LIBERO trên laptop**, chỉ
một cáp USB-C. Runner chạy trong app App Lab `libero-runner`, engine NPU là `main.py` của app `xvla-libero-npu` (nhóm AI,
SHA-256 `3a615d1c…98b5fc`), model là hardlink tới `~/ArduinoApps/xvla-libero-npu/models` (9 file, 928 MB).
Simulation: `server.py --record` (lockstep), lấy ảnh PNG 256×256.

| Thư mục | Đường lệnh | Task | Kết quả | Ghi chú |
|---|---|---|---|---|
| `board-runner-20261126-024704` | mcu | spatial 0 | ABORTED bước 10 | **Lỗi tìm ra trên board:** server giữ khoá trong lúc LIBERO bước (~45 ms), mỗi SETPOINT phải đợi → chỉ ~11 điểm/s → STM32 HOLD `OUTBOX_OVERFLOW` (cơ chế an toàn hoạt động đúng). Đã sửa: `sim_core.tick` không giữ khoá khi bước; gateway tách luồng kéo/chuyển điểm |
| `board-runner-20261126-025351` | mcu | spatial 0 | dừng ở bước 15 | **Lỗi thứ hai:** LIBERO spatial chậm hơn thời gian thực (~63 ms/bước > 50 ms); hàng chờ SETPOINT phía server chỉ 10 điểm → `QUEUE_FULL`. Đã sửa: hàng chờ = 2 chunk (128 điểm), đúng bộ đệm đôi của firmware |
| **`board-runner-20261126-025629`** | **mcu** | **spatial 0** | **SUCCESS bước 75** | 3 vòng; NPU 332–508 ms/chunk; gửi chunk vào STM32 98–113 ms (10 RPC); 85 điểm, kéo→sim ACK median 7,1 ms, max 22 ms; server 0 lệnh bị từ chối |
| `board-runner-20261126-025718` | mcu | object 0 | SUCCESS bước 140 | Lượt thành công, nhưng log gateway ghi nhầm `error: MCU HOLD (ABORT)` khi lượt kết thúc giữa chunk (chính gateway đã ABORT MCU). Đã sửa log; xem lượt chạy lại bên dưới |
| **`board-runner-20261126-025748`** | **direct** | **spatial 0** | **SUCCESS bước 75** | so sánh không qua STM32: cùng bước 75 |
| **`board-runner-20261126-025926`** | **mcu** | **object 0** | **SUCCESS bước 140** | 5 vòng; NPU 345–505 ms; gửi chunk 109–118 ms; 140 điểm, kéo→sim median 7,9 ms, max 25 ms; `error: None` |

Bước thành công **trùng với X-VLA FP32 trên laptop** (spatial 0: 75; object 0: 140 — xem `CONTRACT_franka_ee_v1.md` mục 9)
và với lượt chạy của nhóm AI (spatial 0: 75). Đi qua STM32 không làm đổi kết quả so với gửi thẳng.

## Test lỗi trên board, đường qua STM32 — `fault-tests-20261126-034112/`

`RESULTS.md`: **6/6 PASS** (chunk nhảy 30 cm → STM32 từ chối mã 13; CRC sai → mã 20; IQ8 treo 3 s → STM32 HOLD
`OUTBOX_OVERFLOW` + sim HOLD `HEARTBEAT_TIMEOUT`; app runner bị tắt → gateway ABORT sim, đứng yên sau ≤ 1 bước đang chạy
dở; mất đường IQ8 → laptop → sim HOLD `CONNECTION_LOST` + gateway ABORT STM32; sim chết → runner trên board phát hiện,
STM32 HOLD). Sau 6 lỗi, lượt X-VLA thật spatial 0 vẫn **SUCCESS bước 75**. Tình huống "app bị tắt" lần chấm đầu FAIL vì
tiêu chí chỉ chấp nhận `CONNECTION_LOST`; đã ghi rõ trong RESULTS.md.

## Rút cáp USB-C bằng tay — `unplug-test-20261126-041549/`

**PASS**: sim HOLD `CONNECTION_LOST` ở bước 533, 0 bước thêm, không tự nối lại khi cắm cáp; trên board gateway phát hiện
mất kết nối và ABORT STM32 (HOLD); 533 điểm đã chuyển = 533 bước đã chạy. Trong lúc test, app `xvla-libero-npu` của nhóm AI được tạm dừng (có sự đồng ý) rồi bật lại.

Mỗi thư mục có: `SUMMARY.md` (bảng từng vòng), `run.json` (log runner trên board), `app.log` (console app),
`sim_run.jsonl` (log simulation), video MP4, `prepare.txt` (SHA-256 engine, model), `app_start.txt` (biên dịch + nạp
firmware). Chạy lại: `python board_runner/deploy_runner.py --suite libero_spatial --task-id 0` (xem `docs/BOARD_RUNNER_VI.md`).
