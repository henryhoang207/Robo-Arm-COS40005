"""App Lab entry point của Libero Bench. Bấm Run: sketch được nạp, file này chạy các phép đo MỘT lần.

Kết quả: results/bridge_bench_<thời-gian>.json trong thư mục app (laptop lấy về bằng `board_bench.py pull-bench`).
"""
from pathlib import Path
import time

from arduino.app_utils import App, Bridge

import bench_logic

ROOT = Path(__file__).resolve().parents[1]
done = False


def loop():
    global done
    if done:
        time.sleep(1)
        return
    done = True
    try:
        path = bench_logic.run_all(Bridge, ROOT / 'results', log=lambda m: print(m, flush=True))
        print(f'BENCH_DONE {path}', flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f'BENCH_FAILED {type(exc).__name__}: {exc}', flush=True)


App.run(user_loop=loop)
