# Hướng dẫn chạy board mode LIBERO/Franka

Mọi lệnh chạy trong **WSL Ubuntu**, dùng venv `~/libero` (Python 3.12) đã cài sẵn cho demo X-VLA.
Script `run_wsl.sh` tự bật venv và đặt biến môi trường render GPU, nên không cần gõ lại các biến này.

```bash
cd /mnt/c/RobotArm/libero_board
```

## 1. Kiểm tra nhanh (không cần GPU, khoảng 6 giây)

```bash
bash run_wsl.sh test
```

Lệnh này build lõi firmware rồi chạy toàn bộ test. Kỳ vọng: `franka_mcu host tests: 54 checks, 0 failed` và
`Ran 45 tests ... OK`.

## 2. Mở simulation (terminal 1)

```bash
bash run_wsl.sh server --record
```

- Mở dashboard ở http://localhost:8000 (chỉ để xem: 2 camera, trạng thái lượt chạy, HOLD, số chunk).
- `--record`: mỗi lượt chạy ghi một video MP4 vào `runtime/videos/`.
- Tuỳ chọn khác: `--suite libero_goal --task-id 3`, `--mode realtime`, `--fast`, `--backend fake` (không cần LIBERO).
- Dừng bằng Ctrl+C.

## 3. Cho "board" điều khiển (terminal 2)

Hiện tại runner chạy trên laptop để đóng vai VENTUNO Q:

```bash
bash run_wsl.sh runner --policy wiggle --cycles 4                               # không cần model, tay vẽ vòng tròn
HF_HUB_OFFLINE=1 bash run_wsl.sh runner --policy xvla --suite libero_object --task-id 0
HF_HUB_OFFLINE=1 bash run_wsl.sh runner --policy xvla --suite libero_spatial --task-id 0
```

Mỗi vòng in một dòng:

```
[runner] cycle  1 seq  1 | infer   440 ms | exec  1477 ms | step  60 | RUNNING
```

| Cột | Ý nghĩa |
|---|---|
| `infer` | thời gian model tính 1 chunk 30 điểm |
| `exec` | thời gian sim chạy chunk (30 điểm ở 20 Hz ≈ 1,5 s) |
| `step` | tổng số nhịp đã chạy trong lượt (tối đa 800) |
| cuối dòng | `RUNNING`, `SUCCESS`, `TIMEOUT`, `ABORTED`, hoặc `HOLD <lý do>` |

Nếu chunk bị từ chối, dòng log ghi `REJECTED <MÃ>: <lý do>`; tra bảng mã ở `CONTRACT_franka_ee_v1.md` mục 6.

## 3b. Chạy qua firmware STM32 (MCU giả)

Thêm `--path mcu`: chunk đi qua lõi firmware (`fw/sketch/franka_mcu.cpp`, biên dịch cho laptop), firmware tự phát từng
điểm 20 Hz, gateway chuyển từng điểm tới simulation. Cần build một lần: `bash fw/host/build.sh`.

```bash
bash run_wsl.sh runner --policy wiggle --cycles 4 --path mcu
HF_HUB_OFFLINE=1 bash run_wsl.sh runner --policy xvla --suite libero_object --task-id 0 --path mcu
bash scripts_eval_suites.sh --path mcu           # 4 bộ bài
```

Dashboard sẽ hiện `path: mcu`, `mcu: emulated`. Log runner có thêm `mcu_rpc_calls`, `mcu_submit_ms` mỗi vòng và mục
`mcu` ở cuối (số điểm đã chuyển, lỗi nếu có, trạng thái MCU). Chi tiết giao thức ở `CONTRACT_franka_ee_v1.md` mục 8.

## 4. Test lỗi

```bash
bash scripts_fault_kill.sh        # server phải đang chạy: tắt runner giữa chunk -> HOLD / ABORTED
bash scripts_eval_suites.sh       # X-VLA trên 4 bộ bài qua server
```

## 5. Kết quả nằm ở đâu

| Thư mục | Nội dung |
|---|---|
| `runtime/runs/<run_id>.jsonl` | log phía simulation: run_start, accepted, started, completed, rejected, hold, episode_result |
| `runtime/runner-runs/*.json` | log phía runner: thời gian từng vòng, kết quả cuối |
| `runtime/videos/*.mp4` | video 20 fps (trái: agentview, phải: wrist), khi bật `--record` |
| `runtime/.board-token` | token xác thực; khi lên board thì `adb push` file này |

## 6. Khi lên board thật (sau khi có thông tin từ nhóm AI)

```bash
adb reverse tcp:5050 tcp:5050
adb reverse tcp:18000 tcp:8000
```

Runner trên IQ8 dùng `BoardLink(host='127.0.0.1', tcp_port=5050, http_port=18000, token=...)`, chỉ cần thay phần policy
bằng model trên board. Server trên laptop giữ nguyên.

## Xử lý lỗi

| Hiện tượng | Cách sửa |
|---|---|
| `Address already in use` | Server cũ còn chạy: `pkill -f "[s]erver.py"` |
| Runner báo `BUSY` | Đã có runner khác đang nối; tắt nó, hoặc đợi 1–2 s sau khi nó thoát |
| Runner báo `HOLD_LATCHED` / `EPISODE_ENDED` | Lượt trước đã dừng; runner tự RESET khi chạy lại (bỏ `--no-reset`) |
| Treo ở `Do you want to specify a custom path...` | Dùng `run_wsl.sh` (đã có `echo N`) |
| Ảnh đen / lỗi EGL | Chạy qua `run_wsl.sh` để có đủ biến môi trường; cập nhật driver NVIDIA rồi `wsl --shutdown` |

## 7. Ngày có board

Xem `docs/BOARD_BENCH_VI.md`: một lệnh `python board_bench/board_bench.py all`, bấm Run app "Libero Bench" trong App Lab,
rồi `pull-bench` và `report`. Có thể chạy thử trước không cần board bằng `--rehearsal`.
