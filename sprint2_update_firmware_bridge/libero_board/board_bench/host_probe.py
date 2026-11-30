"""Chạy trên HOST IQ8 của VENTUNO Q (laptop gửi mã qua stdin của `adb shell`). Chỉ dùng thư viện chuẩn.

Đo qua `adb reverse` (cáp USB-C):
  - RTT và độ lệch đồng hồ board <-> laptop (kiểu NTP, lấy mẫu có RTT nhỏ nhất)
  - tốc độ tải các khối 50 KB .. 500 KB (cỡ một observation PNG ~250 KB)
  - nếu server simulation đang chạy: thời gian lấy một /api/observation thật (png và jpeg)
In đúng một dòng `PROBE_RESULT {json}`.
"""
import argparse
import json
import platform
import socket
import statistics
import time
import urllib.request


def get(url, timeout=10):
    t0 = time.time()
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = r.read()
    return body, t0, time.time()


def summary(xs):
    if not xs:
        return {'n': 0}
    s = sorted(xs)
    return {'n': len(s), 'min': round(s[0], 3), 'median': round(statistics.median(s), 3), 'max': round(s[-1], 3)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=18001)
    p.add_argument('--obs-port', type=int, default=18000)
    p.add_argument('--reps', type=int, default=5)
    a = p.parse_args()
    base = f'http://127.0.0.1:{a.port}'
    out = {'board_host': socket.gethostname(), 'python': platform.python_version(), 'board_time': time.time()}

    rtts, best = [], None
    for _ in range(30):
        body, t0, t1 = get(f'{base}/ping')
        laptop = int(body) / 1e9
        rtt = (t1 - t0) * 1000
        rtts.append(rtt)
        if best is None or rtt < best[0]:
            best = (rtt, (laptop - (t0 + t1) / 2) * 1000)
    out['rtt_ms'] = summary(rtts)
    out['clock'] = {'laptop_minus_board_ms': round(best[1], 3), 'best_rtt_ms': round(best[0], 3),
                    'uncertainty_ms': round(best[0] / 2, 3)}

    blobs = {}
    for size in (50_000, 120_000, 250_000, 500_000):
        times = []
        for _ in range(a.reps):
            body, t0, t1 = get(f'{base}/blob?size={size}')
            assert len(body) == size, (len(body), size)
            times.append((t1 - t0) * 1000)
        med = statistics.median(times)
        blobs[str(size)] = {'ms': summary(times), 'mbit_s': round(size * 8 / (med / 1000) / 1e6, 1)}
    out['blobs'] = blobs

    obs = {}
    for enc in ('png', 'jpeg'):
        try:
            times, size = [], 0
            for _ in range(a.reps):
                body, t0, t1 = get(f'http://127.0.0.1:{a.obs_port}/api/observation?encoding={enc}')
                times.append((t1 - t0) * 1000)
                size = len(body)
            obs[enc] = {'ms': summary(times), 'json_bytes': size}
        except Exception as exc:  # noqa: BLE001
            obs[enc] = {'error': f'{type(exc).__name__}: {exc}'[:160]}
    out['observation'] = obs
    print('PROBE_RESULT ' + json.dumps(out), flush=True)


main()
