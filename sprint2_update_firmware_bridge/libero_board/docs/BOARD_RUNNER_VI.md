# Runner IQ8: X-VLA trên NPU → STM32 → LIBERO

Chuỗi hoàn chỉnh của Project A trên phần cứng thật, chỉ một cáp USB-C:

```
VENTUNO Q                                                                   LAPTOP (WSL)
┌─ container App Lab "Libero Runner" ──────────────────────────────┐        ┌────────────────────────┐
│ main.py                                                          │        │ server.py              │
│  ├ XVLAOnboardEngine (engine NPU của nhóm AI, W8A16, ~0,4 s)     │        │  LIBERO (Franka)       │
│  ├ BoardLink ── runtime/control.sock, obs.sock ──┐               │        │  kiểm tra lại từng điểm│
│  └ McuGateway ── Bridge "franka_mcu_v1" ──┐      │               │        │  chấm điểm, video, log │
└────────────────────────────────────────── │ ──── │ ──────────────┘        └──────────▲─────────────┘
   STM32H5F5: franka_mcu (kiểm tra chunk,   │      │ host_relay.py (host IQ8)          │
   tự phát 20 Hz, watchdog, HOLD) ◄─────────┘      └──► 127.0.0.1:5050 / 18000 ── adb reverse ──┘
```

- Runner phải chạy **trong container App Lab**: chỉ container mới gọi được STM32 (socket `/run/arduino-router.sock`
  thuộc nhóm `arduino-router`, user `arduino` trên host không có quyền) và đã có NPU (app `xvla-libero-npu` làm vậy).
- Container có mạng riêng, không thấy `127.0.0.1` của host nơi `adb reverse` kết thúc → `host_relay.py` chạy trên host,
  tạo Unix socket trong thư mục app (bind-mount vào container), giống Sprint 1.
- Model không chép lại: `deploy_runner.py` tạo **hardlink** tới `~/ArduinoApps/xvla-libero-npu/models/*` (không tốn
  thêm đĩa, không sửa file của nhóm AI) và chép `main.py` của họ thành `python/xvla_npu_engine.py` (ghi SHA-256).
- Code điều khiển trong container (`runner.py`, `mcu_link.py`, `contract.py`) là **đúng file đã test trên laptop**.
  Firmware nạp lên STM32 là `fw/sketch` (khi app start, App Lab biên dịch và nạp).

## Chạy

```bash
cd /mnt/c/RobotArm/libero_board
bash run_wsl.sh server --record                                            # terminal 1: LIBERO trên laptop
source ~/libero/bin/activate
python board_runner/deploy_runner.py --suite libero_spatial --task-id 0    # terminal 2: qua STM32
python board_runner/deploy_runner.py --suite libero_spatial --task-id 0 --path direct   # so sánh, bỏ STM32
```

Lần đầu `app start` cài `onnxruntime-qnn`, `numpy`, `tokenizers`, `pillow` từ PyPI vào `.cache/.venv` của app (board cần
Internet) và biên dịch firmware, mất vài phút. Các lần sau nhanh hơn.

Kết quả: `docs/evidence/board-runner-<thời-gian>/`
`SUMMARY.md` (bảng thời gian từng vòng), `run.json` (log runner), `app.log` (console app), `sim_run.jsonl` (log
simulation), video MP4 (nếu server chạy `--record`), `prepare.txt` (SHA-256 engine, số file model).

## Kết quả trên board (26/11/2026)

| Lượt | Kết quả |
|---|---|
| spatial 0, qua STM32 | **SUCCESS bước 75**; NPU 332–508 ms/chunk; gửi chunk vào STM32 ~100 ms; điểm tới sim median 7 ms |
| object 0, qua STM32 | **SUCCESS bước 140**; 5 vòng |
| spatial 0, gửi thẳng | **SUCCESS bước 75** (cùng kết quả) |

Chi tiết và hai lỗi đã sửa: `docs/evidence/BOARD_RUNNER_RUNS_2026-11-26.md`.

Lưu ý khi đọc console: `arduino-app-cli app logs --follow` in lại cả log của lượt trước. `deploy_runner.py` chỉ nhận dòng
`RUN_DONE`/`RUN_FAILED` có đúng `run_tag` của lượt mình.

## Test trên laptop (không cần board)

`tests/test_board_runner.py` chạy `main.py` thật của app + `host_relay.py` thật (Unix socket) + firmware thật (MCU giả)
+ server thật; chỉ thay `arduino.app_utils` và engine NPU bằng bản giả. Có trong `bash run_wsl.sh test`.
