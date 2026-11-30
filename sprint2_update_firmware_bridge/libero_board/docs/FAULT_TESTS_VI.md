# Test lỗi trên board thật — đường lệnh qua STM32

Bổ sung cho SO101-38 (Sprint 1, đường gửi thẳng) và phần "test lỗi khi có MCU" mà report SO101-19 còn thiếu.
Mọi lỗi được chèn **khi tay đang chạy chunk** (bước ≥ 45, giữa chunk thứ 2).

## Tự động (6 tình huống, ~10 phút)

```bash
cd /mnt/c/RobotArm/libero_board && source ~/libero/bin/activate
python board_runner/fault_tests.py --recovery
```

Script tự bật server LIBERO, chạy runner trên board với policy `wiggle` (vòng tròn 3 cm, 12 chunk, không dùng NPU
nên chạy dài và tất định), chèn lỗi, lấy mẫu trạng thái sim sau 0,5 / 1,5 / 3 / 4,5 / 6 s, rồi chấm PASS/FAIL.
`--recovery`: cuối cùng chạy một lượt X-VLA thật (spatial 0) để chứng minh hệ thống khôi phục.

| Tình huống | Cách chèn | Kỳ vọng |
|---|---|---|
| `mcu_reject_jump` | runner làm chunk thứ 3 nhảy 30 cm (config `fault: jump`) | STM32 từ chối cả chunk (`STEP_TOO_LARGE` 13); không điểm nào tới sim; sim dừng ở bước 60 |
| `mcu_reject_crc` | CRC của chunk thứ 3 bị làm sai (`fault: crc`) | STM32 từ chối (`CRC_MISMATCH` 20); không điểm nào tới sim |
| `iq8_freeze` | `docker pause` container runner 3 s | STM32 HOLD `OUTBOX_OVERFLOW` (≤ 0,3 s); sim HOLD `HEARTBEAT_TIMEOUT` (~2 s); tay đứng yên |
| `iq8_app_killed` | `arduino-app-cli app stop` giữa chunk | sim HOLD `CONNECTION_LOST` ngay; không bước thêm |
| `relay_killed` | giết relay trên host IQ8 (mất đường IQ8 → laptop) | sim HOLD `CONNECTION_LOST`; gateway ABORT STM32 |
| `sim_crash` | giết server simulation trên laptop | runner trên board phát hiện mất kết nối, gateway ABORT STM32 → MCU HOLD |

Kết quả: `docs/evidence/fault-tests-<thời-gian>/RESULTS.md` (bảng PASS/FAIL + bằng chứng), `results.json`, và một thư mục
mỗi tình huống (`deploy.log`, `app.log`, `run.json`, `sim_run.jsonl`, video).

## Thủ công: rút cáp USB-C giữa chunk

1. Terminal 1: `bash run_wsl.sh server --record`; mở http://localhost:8000.
2. Terminal 2 (chạy dài ~45 s, tay vẽ vòng tròn liên tục):
   ```bash
   python board_runner/deploy_runner.py --suite libero_object --task-id 0 --policy wiggle --cycles 30 --timeout 120
   ```
3. Khi dashboard hiện **Bước > 60** và tay đang chuyển động: **rút cáp USB-C**.
4. Kỳ vọng ở laptop: dashboard `HOLD: CONNECTION_LOST`, `ABORTED`, số bước đứng yên.
   Kỳ vọng ở board: relay chết theo cáp → gateway mất kết nối → ABORT STM32; nếu gateway không kịp gửi ABORT,
   STM32 vẫn tự HOLD vì không ai kéo outbox (≤ 0,3 s).
5. Cắm lại cáp, đợi ~10 s: tay **không** tự chạy lại. Lượt sau (`deploy_runner.py ...`) in `RUNNER STM32 probe:` với
   `hold_reason` cho biết STM32 đã HOLD vì lý do gì.
