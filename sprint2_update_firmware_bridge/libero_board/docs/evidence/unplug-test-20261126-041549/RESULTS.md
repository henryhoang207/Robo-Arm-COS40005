# Rút cáp USB-C giữa chunk — đường lệnh qua STM32 (26/11/2026, 04:16)

**Kết quả: PASS.**

Thiết lập: runner `libero-runner` trên IQ8 (policy `wiggle`, vòng tròn 3 cm liên tục), mỗi chunk đi qua firmware
`franka_mcu` trên STM32 rồi tới LIBERO trên laptop; server `--max-steps 4000` để tay chạy đủ lâu. Người dùng rút cáp
USB-C nối VENTUNO Q – laptop khi tay đang chuyển động (chunk 17, bước ~530), đợi ~10 s, rồi cắm lại.

| Phía | Quan sát | Nguồn |
|---|---|---|
| Laptop (sim) | HOLD `CONNECTION_LOST`, lượt `ABORTED` ở **bước 533**; bước cuối khi còn chạy là 532 | `unplug_watch.json` (lấy mẫu 100 ms) |
| Laptop (sim) | **0 bước thêm** trong 30 s sau HOLD; **không tự nối lại** sau khi cắm cáp | `unplug_watch.json`: `steps_after_hold: 0`, `reconnected_after_hold: false` |
| Board (gateway) | phát hiện `LinkError: Connection closed by simulator` → **ABORT STM32** | `run/run_20261126-041558-mcu.json` → `mcu.error` |
| Board (STM32) | kết thúc ở **HOLD** (`ABORT`) | `mcu.final_state`, `mcu.hold_reason` |
| Board (đối chiếu) | gateway đã chuyển **533 điểm** = sim đã chạy **533 bước**: không điểm nào MCU phát ra mà bị kẹt/chạy sau khi mất cáp | `mcu.forwarded_setpoints` |
| Board (runner) | `BrokenPipeError` → `RUN_FAILED`, không treo | `board_after_replug.txt` |

Trước khi rút: 17 chunk × 30 điểm chạy bình thường, mỗi chunk 1,52–1,60 s; kéo điểm khỏi MCU → sim ACK median 7,0 ms,
p95 12,8 ms, max 68,6 ms; hàng chờ gateway tối đa 3 điểm.

Ghi chú: app `xvla-libero-npu` của nhóm AI được tạm dừng trong bài test (có sự đồng ý) và đã bật lại sau đó; app
`libero-runner` được dừng sau khi cắm lại cáp (lúc rút cáp, `deploy_runner.py` không còn adb để dừng nó).
