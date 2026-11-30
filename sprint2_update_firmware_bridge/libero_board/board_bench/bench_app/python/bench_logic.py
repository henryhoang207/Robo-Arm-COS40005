"""Phép đo Bridge/RPC IQ8 <-> STM32H5F5. Chỉ dùng thư viện chuẩn (không cần NumPy trong container App Lab).

`bridge` là bất kỳ đối tượng nào có `call(method, *params, timeout=...)` giống `arduino.app_utils.Bridge`.
Test trên laptop dùng FakeBridge (tests/test_board_bench.py) với MCU giả.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import platform
import socket
import statistics
import struct
import time
import zlib

BENCH_VERSION = 1
SIZES = (1, 2, 4, 8, 12, 16, 24, 32, 34, 40, 41, 48, 56, 64, 80, 96, 128)
BIG = 2_000_000_000            # số int32 chiếm 5 byte MessagePack: trường hợp xấu nhất

# franka_mcu_v1 (khớp fw/sketch/franka_mcu.h)
V = 1
OP = {'PROBE': 0, 'OPEN': 1, 'HEARTBEAT': 2, 'BEGIN': 3, 'PART': 4, 'COMMIT': 5, 'PULL': 6, 'FEEDBACK': 7,
      'ABORT': 8, 'RESUME': 9}
HEADER = 9
PER_PART = 4
BASE_UM = [-600000, 0, 0]                          # libero_object
START = [-153000, -6000, 248000, 3141000, 0, 0]    # tư thế đầu đo 23/11 (µm, µrad)


def _now_ms() -> float:
    return time.monotonic() * 1000.0


def stats(values: list[float]) -> dict:
    if not values:
        return {'n': 0}
    s = sorted(values)
    pick = lambda q: s[min(len(s) - 1, int(math.ceil(q * len(s))) - 1)]
    return {'n': len(s), 'min': round(s[0], 3), 'median': round(statistics.median(s), 3),
            'p95': round(pick(0.95), 3), 'p99': round(pick(0.99), 3), 'max': round(s[-1], 3),
            'mean': round(statistics.fmean(s), 3)}


def rpc(bridge, method: str, *params, timeout: float = 1.0):
    return bridge.call(method, *params, timeout=timeout)


# ---------- Bridge thuần ----------

def size_sweep(bridge, log) -> dict:
    rows, max_ok, fails = [], 0, 0
    for n in SIZES:
        payload = [BIG if i % 2 == 0 else -BIG for i in range(n)]
        t = _now_ms()
        try:
            reply = list(rpc(bridge, 'bench_echo', payload))
            ok = reply == payload
            err = '' if ok else f'echo mismatch (got {len(reply)} values)'
        except Exception as exc:  # noqa: BLE001
            ok, err = False, f'{type(exc).__name__}: {exc}'[:200]
        rows.append({'ints': n, 'ok': ok, 'ms': round(_now_ms() - t, 3), 'error': err})
        log(f'  echo {n:3d} ints: {"OK" if ok else "FAIL " + err}')
        if ok:
            max_ok, fails = n, 0
        else:
            fails += 1
            if fails >= 2:
                break
    return {'rows': rows, 'max_ok_ints': max_ok}


def latency(bridge, n_ints: int, count: int) -> dict:
    payload = [BIG] * n_ints
    times, errors = [], 0
    for _ in range(count):
        t = _now_ms()
        try:
            rpc(bridge, 'bench_echo', payload)
            times.append(_now_ms() - t)
        except Exception:  # noqa: BLE001
            errors += 1
    return {'ints': n_ints, 'errors': errors, 'ms': stats(times)}


def throughput(bridge, seconds: float = 2.0) -> dict:
    end, calls = time.monotonic() + seconds, 0
    t0 = time.monotonic()
    while time.monotonic() < end:
        rpc(bridge, 'bench_echo', [1, 2, 3])
        calls += 1
    return {'calls': calls, 'calls_per_s': round(calls / (time.monotonic() - t0), 1)}


def clock_offset(bridge, samples: int = 30) -> dict:
    """offset = uptime MCU (ms) - monotonic IQ8 (ms), ước lượng theo lần gọi có RTT nhỏ nhất (kiểu NTP)."""
    best = None
    for _ in range(samples):
        t0 = _now_ms()
        up = int(list(rpc(bridge, 'bench_uptime'))[0]) & 0xFFFFFFFF
        t1 = _now_ms()
        rtt = t1 - t0
        if best is None or rtt < best[0]:
            best = (rtt, up - (t0 + t1) / 2)
    return {'offset_ms': round(best[1], 3), 'best_rtt_ms': round(best[0], 3), 'uncertainty_ms': round(best[0] / 2, 3)}


# ---------- firmware thật trên STM32 ----------

class Franka:
    def __init__(self, bridge):
        self.bridge = bridge
        self.epoch = int.from_bytes(os.urandom(4), 'little') % (2**31 - 2) + 1
        self.calls = 0

    def op(self, name: str, *fields: int) -> list[int]:
        self.calls += 1
        req = [V, OP[name], 0 if name == 'PROBE' else self.epoch, *[int(f) for f in fields]]
        reply = list(rpc(self.bridge, 'franka_mcu_v1', req))
        if len(reply) < HEADER or reply[0] != V:
            raise RuntimeError(f'bad reply to {name}: {reply}')
        return reply

    def submit(self, points: list[list[int]], seq: int) -> tuple[int, int, float]:
        t = _now_ms()
        calls0 = self.calls
        crc = zlib.crc32(struct.pack(f'<{len(points) * 7}i', *[v for p in points for v in p]))
        crc = crc - 2**32 if crc >= 2**31 else crc
        r = self.op('BEGIN', seq, 1, len(points), crc)
        if r[1] == 0:
            for off in range(0, len(points), PER_PART):
                part = points[off:off + PER_PART]
                r = self.op('PART', seq, off, len(part), *[v for p in part for v in p])
                if r[1] != 0:
                    break
            else:
                r = self.op('COMMIT', seq)
        return r[1], self.calls - calls0, _now_ms() - t


def line(n: int, dz_um: int = 2000, start=START) -> list[list[int]]:
    return [[start[0], start[1], start[2] + dz_um * (i + 1), *start[3:6], -1000] for i in range(n)]


def franka_tests(bridge, offset_ms: float | None, log) -> dict:
    f = Franka(bridge)
    out: dict = {}
    p = f.op('PROBE')
    out['probe'] = {'state': p[2], 'firmware': p[HEADER], 'uptime_ms': p[HEADER + 1]}
    out['open_code'] = f.op('OPEN', *BASE_UM, *START)[1]
    bad = line(8)
    bad[4][0] += 300000
    out['reject_code_step'] = f.submit(bad, 0)[0]          # kỳ vọng 13 STEP_TOO_LARGE
    code, calls, ms = f.submit(line(30), 1)
    out['submit'] = {'code': code, 'rpc_calls': calls, 'ms': round(ms, 3)}
    log(f'  franka submit 30 pts: code {code}, {calls} RPC calls, {ms:.1f} ms')
    # Kéo outbox liên tục tới khi đủ 30 điểm
    pulls, got, mcu_ms, arrive, lateness = 0, [], [], [], []
    end = time.monotonic() + 4.0
    while len(got) < 30 and time.monotonic() < end:
        r = f.op('PULL')
        pulls += 1
        if r[HEADER] == 1:
            now = _now_ms()
            got.append(r[HEADER + 2])
            mcu_ms.append(r[HEADER + 4] & 0xFFFFFFFF)
            arrive.append(now)
            if offset_ms is not None:
                lateness.append(now - ((r[HEADER + 4] & 0xFFFFFFFF) - offset_ms))
        elif r[2] == 0:
            out['unexpected_hold_reason'] = r[4]
            break
    diffs = lambda xs: [b - a for a, b in zip(xs, xs[1:])]
    out['stream'] = {'points': len(got), 'in_order': got == list(range(len(got))), 'pull_calls': pulls,
                     'mcu_interval_ms': stats([float(d) for d in diffs(mcu_ms)]),
                     'arrival_interval_ms': stats(diffs(arrive)),
                     'lateness_ms': stats(lateness)}
    log(f'  franka stream: {len(got)}/30 points, mcu interval {out["stream"]["mcu_interval_ms"].get("median")} ms')
    # IQ8 ngừng kéo -> outbox đầy -> MCU phải HOLD (OUTBOX_OVERFLOW = 4)
    f.op('HEARTBEAT')
    code, _, _ = f.submit(line(30), 2)
    time.sleep(0.8)
    r = f.op('HEARTBEAT')
    out['stall_test'] = {'submit_code': code, 'state': r[2], 'hold_reason': r[4]}
    f.op('ABORT')
    return out


# ---------- chạy tất cả ----------

def run_all(bridge, out_dir: Path, log=print) -> Path:
    res: dict = {'bench_version': BENCH_VERSION, 'started': time.strftime('%Y-%m-%d %H:%M:%S'),
                 'host': socket.gethostname(), 'python': platform.python_version(), 'platform': platform.platform()}
    log('[bench] uptime / clock offset')
    res['clock'] = clock_offset(bridge)
    log(f'[bench] {res["clock"]}')
    log('[bench] packet size sweep')
    res['size_sweep'] = size_sweep(bridge, log)
    log('[bench] latency')
    res['latency'] = {'echo_3': latency(bridge, 3, 200), 'echo_34': latency(bridge, 34, 200)}
    if res['size_sweep']['max_ok_ints'] >= 41:
        res['latency']['echo_41'] = latency(bridge, 41, 100)
    log(f'[bench] {res["latency"]}')
    res['throughput'] = throughput(bridge)
    log(f'[bench] throughput {res["throughput"]}')
    log('[bench] franka_mcu_v1 on the STM32')
    try:
        res['franka'] = franka_tests(bridge, res['clock']['offset_ms'], log)
    except Exception as exc:  # noqa: BLE001
        res['franka'] = {'error': f'{type(exc).__name__}: {exc}'}
    res['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f'bridge_bench_{time.strftime("%Y%m%d-%H%M%S")}.json'
    path.write_text(json.dumps(res, indent=1), encoding='utf8')
    return path
