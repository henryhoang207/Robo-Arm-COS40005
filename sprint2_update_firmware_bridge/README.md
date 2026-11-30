# Sprint 2 — IoT: VENTUNO Q ↔ LIBERO (Franka)

Phần việc IoT của Sprint 2: nối board VENTUNO Q với simulation LIBERO trên laptop qua một cáp USB-C, đường giao tiếp
Bridge/RPC giữa IQ8 (chip AI) và STM32H5F5 (chip IoT), và firmware `franka_mcu` trên STM32.

Chuỗi chạy: **X-VLA trên NPU (IQ8) → firmware STM32 kiểm tra + phát lại 20 Hz → LIBERO trên laptop**.

| Phần | Vị trí |
|---|---|
| Kết nối board ↔ sim | `libero_board/server.py`, `sim_core.py`, `libero_backend.py`, `contract.py`, `web/`, `board_runner/host_relay.py` |
| Bridge/RPC IQ8 ↔ STM32 | `libero_board/mcu_link.py`, `runner.py`, `board_runner/`, `board_bench/` |
| Firmware STM32 | `libero_board/fw/sketch/` (nạp bằng App Lab), `libero_board/fw/host/` (54 kiểm tra trên laptop) |
| Contract | `libero_board/docs/CONTRACT_franka_ee_v1.md` |
| Hướng dẫn, demo | `libero_board/docs/HUONG_DAN_VI.md`, `DEMO_VI.md`, `BOARD_RUNNER_VI.md`, `FAULT_TESTS_VI.md` |
| Bằng chứng (26/11/2026, board thật) | `libero_board/docs/evidence/` — `BOARD_RUNNER_RUNS_2026-11-26.md` là bảng tổng hợp |

Không có trong thư mục này: LIBERO và model X-VLA (cài theo hướng dẫn của nhóm), engine NPU của nhóm AI (script deploy
chép từ app `xvla-libero-npu` trên board).

Chạy test: `cd libero_board && bash run_wsl.sh test` (cần venv `~/libero`).
