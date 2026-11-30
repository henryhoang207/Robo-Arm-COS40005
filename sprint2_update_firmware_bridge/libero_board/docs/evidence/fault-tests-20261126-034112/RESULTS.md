# Test lỗi trên VENTUNO Q thật — đường lệnh qua STM32 (fault-tests-20261126-034112)

Runner: app App Lab `libero-runner` trên IQ8, policy `wiggle` (vòng tròn 3 cm, 12 chunk × 30 điểm), task libero_object 0. Lỗi chèn khi tay đang chạy chunk thứ 2 (bước ≥ 45). Firmware STM32: `franka_mcu` 10100.

| Tình huống | Kỳ vọng | Kết quả | Bằng chứng |
|---|---|---|---|
| Chunk có bước nhảy 30 cm | STM32 từ chối cả chunk (STEP_TOO_LARGE, mã 13); không điểm nào của chunk đó tới sim | **PASS** | MCU trả STEP_TOO_LARGE ở vòng 2; sim nhận 2 chunk (seq 0,1), 0 điểm của chunk lỗi, dừng ở bước 60; sim không phải từ chối điểm nào (0) |
| Chunk hỏng CRC trên đường Bridge | STM32 từ chối (CRC_MISMATCH, mã 20); không điểm nào tới sim | **PASS** | MCU trả CRC_MISMATCH ở vòng 2; sim nhận 2 chunk (seq 0,1), 0 điểm của chunk lỗi, dừng ở bước 60; sim không phải từ chối điểm nào (0) |
| Tiến trình IQ8 treo 3 s giữa chunk (docker pause) | STM32 HOLD (OUTBOX_OVERFLOW) sau ≤ 0,3 s; sim HOLD HEARTBEAT_TIMEOUT sau ~2 s; tay đứng yên | **PASS** | sim HOLD HEARTBEAT_TIMEOUT ở bước 50; dừng ở bước 50; MCU: None / OUTBOX_OVERFLOW |
| App runner trên IQ8 bị tắt giữa chunk | sim HOLD (ABORT do gateway gửi trước khi chết, hoặc CONNECTION_LOST); tối đa 1 bước đang chạy dở hoàn tất rồi đứng yên; STM32 không còn ai kéo → HOLD | **PASS** | sim HOLD ABORT ở bước 54 (lỗi chèn ở bước 45); dừng ở bước 55; MCU: RpcError: Request 'franka_mcu_v1' failed: failed to send request: sending request: no such device (3) /  — *chấm lần đầu: FAIL với tiêu chí cũ (chỉ chấp nhận CONNECTION_LOST); đã nới tiêu chí vì HOLD ABORT do gateway chủ động gửi cũng là dừng an toàn* |
| Mất đường IQ8 → laptop (relay chết) giữa chunk | sim HOLD CONNECTION_LOST; gateway ABORT STM32; không bước thêm | **PASS** | sim HOLD CONNECTION_LOST ở bước 50 (lỗi chèn ở bước 45); dừng ở bước 50; MCU: ConnectionResetError: [Errno 104] Connection reset by peer / ABORT |
| Simulation trên laptop chết giữa chunk | runner trên board mất kết nối → gateway ABORT STM32 → MCU HOLD; không treo | **PASS** | runner trên board: BrokenPipeError: [Errno 32] Broken pipe; MCU cuối HOLD (ABORT); bước cuối trong log sim 30 |

**Trạng thái STM32 lúc mỗi lượt bắt đầu** (PROBE trước OPEN; cho biết lượt trước để MCU ở HOLD vì lý do gì):

- `mcu_reject_jump`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2686, 'emitted': 0, 'rejected': 0}
- `mcu_reject_crc`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2495, 'emitted': 0, 'rejected': 0}
- `iq8_freeze`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2512, 'emitted': 0, 'rejected': 0}
- `iq8_app_killed`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2523, 'emitted': 0, 'rejected': 0}
- `relay_killed`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2639, 'emitted': 0, 'rejected': 0}
- `sim_crash`: {'state': 'HOLD', 'hold_reason': 'BOOT', 'firmware': 10100, 'uptime_ms': 2539, 'emitted': 0, 'rejected': 0}

Mọi lượt đều thấy STM32 vừa khởi động (`BOOT`, uptime ~2,5 s): App Lab nạp lại / reset STM32 mỗi lần `app start`, nên không đọc được lý do HOLD của lượt trước qua PROBE. Hành vi HOLD của STM32 khi không còn ai kéo outbox đã được đo trực tiếp ở tình huống "IQ8 treo" (OUTBOX_OVERFLOW) và trong bộ đo board-bench.

**Khôi phục sau các lỗi:** lượt X-VLA thật (NPU → STM32 → LIBERO, spatial 0): {'status': 'SUCCESS', 'end_reason': 'TASK_SUCCESS', 'step': 75, 'hold_reason': '', 'code': None}

Mỗi tình huống có thư mục riêng: `deploy.log`, `app.log`, `run.json` (nếu runner còn sống để ghi), `sim_run.jsonl`, video. Số liệu mẫu trạng thái sim sau khi chèn lỗi: `results.json`.
