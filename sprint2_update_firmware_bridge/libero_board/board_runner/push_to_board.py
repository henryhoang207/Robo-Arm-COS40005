#!/usr/bin/env python3
"""Đẩy phần IoT (không gồm simulation) lên VENTUNO Q qua USB-C. Chạy trên LAPTOP (WSL), KHÔNG cần bật server sim.

  python board_runner/push_to_board.py              # chép app + firmware lên board, kiểm tra SHA-256 từng file
  python board_runner/push_to_board.py --dry-run    # chỉ liệt kê những gì sẽ được chép, không đụng tới board
  python board_runner/push_to_board.py --rehearsal  # thử toàn bộ trên laptop (board giả ở runtime/rehearsal-board/)

Được chép lên ~/ArduinoApps/libero-runner trên board:
  python/main.py, requirements.txt       app App Lab chạy trên IQ8
  python/runner.py, contract.py, mcu_link.py   vòng lặp runner + contract franka_ee_v1 + gateway Bridge/RPC
  sketch/franka_mcu.{h,cpp}, sketch.ino, sketch.yaml   firmware STM32H5F5
  app.yaml, config.json                  khai báo app + cấu hình mặc định (chế độ chờ lệnh)
Sau khi chép: hardlink model + chép engine NPU từ app xvla-libero-npu của nhóm AI (đã có sẵn trên board).
KHÔNG chép: server.py, sim_core.py, libero_backend.py, web/ (simulation ở lại laptop), runtime/, docs/.
Firmware được App Lab biên dịch + nạp vào STM32 ở lần `arduino-app-cli app start` đầu tiên (deploy_runner.py làm việc này).
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'board_bench'))
from board_bench import Adb, LocalBoard, find_adb, say  # noqa: E402
from deploy_runner import APP_DIR, APP_NAME, BOARD_APPS, PREPARE, stage  # noqa: E402

VERIFY = f'cd {APP_DIR} && find . -type f -not -path "./models/*" -not -path "./results/*" -not -path "./runtime/*" ' \
         '-not -name xvla_npu_engine.py | sort | xargs sha256sum'


def local_hashes(st: Path) -> dict:
    return {('./' + p.relative_to(st).as_posix()): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(st.rglob('*')) if p.is_file()}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--adb', help='đường dẫn adb.exe (mặc định: tự tìm adb của Arduino App Lab)')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--rehearsal', action='store_true')
    args = p.parse_args(argv)

    token_file = ROOT / 'runtime' / '.board-token'
    if not token_file.exists():
        say(f'LỖI: thiếu {token_file} (token dùng chung với server sim).')
        return 1
    cfg = {'suite': 'libero_spatial', 'task_id': 0, 'init_state': 0, 'seed': 1000, 'cycles': 30, 'path': 'mcu',
           'token': token_file.read_text().strip(), 'encoding': 'png', 'run_tag': 'pushed', 'policy': 'xvla',
           'fault': '', 'fault_cycle': 2, 'wait': True}
    st = stage(cfg)
    want = local_hashes(st)
    say(f'Sẽ chép {len(want)} file lên {APP_DIR}:')
    for f in want:
        say(f'  {f}')
    if args.dry_run:
        return 0

    board = LocalBoard() if args.rehearsal else Adb(find_adb(args.adb))
    board.connect()
    say(f'Board: {board.serial}')
    if args.rehearsal:
        board.push(st, str(board.apps))
        app_dir = board.apps / APP_NAME
        have = local_hashes(app_dir)
    else:
        board.push(st, BOARD_APPS)
        say(board.script(PREPARE, timeout=120).strip())
        have = {}
        for line in board.script(VERIFY, timeout=60).splitlines():
            parts = line.split()
            if len(parts) == 2:
                have[parts[1]] = parts[0]
    bad = [f for f, h in want.items() if have.get(f) != h]
    if bad:
        say(f'LỖI: {len(bad)} file trên board không khớp: {bad}')
        return 1
    say(f'OK: {len(want)}/{len(want)} file trên board khớp SHA-256 với laptop.')
    say('Bước tiếp theo (cần server sim): python board_runner/deploy_runner.py --suite libero_spatial --task-id 0')
    return 0


if __name__ == '__main__':
    sys.exit(main())
