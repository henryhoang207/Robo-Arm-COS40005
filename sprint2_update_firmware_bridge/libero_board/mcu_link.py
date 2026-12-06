"""Command path through the STM32 (contract franka_ee_v1, v1.1): Bridge/RPC encoding, fake MCU, and the IQ8 gateway.

    runner (IQ8) --submit chunk--> McuGateway --BEGIN/PART/COMMIT--> MCU (STM32H5F5 or fake MCU)
                                        ^                                  | keeps the 20 Hz pace itself
                                        +------------- PULL <--------------+ (outbox of due points)
                                        +--SETPOINT--> simulation server on the laptop (over USB-C)

`mcu_call(list[int]) -> list[int]` has the same signature as Bridge.call in App Lab. The fake MCU (`FakeMcu`) runs the
SAME firmware core, fw/sketch/franka_mcu.cpp, compiled for the laptop (fw/host/build/libfranka_mcu.so), so the checks,
queue, 20 Hz pace and watchdog are those of the real firmware, not a Python rewrite.
"""
from __future__ import annotations

from collections import deque
import ctypes
import math
from pathlib import Path
import secrets
import threading
import time
from typing import Callable

import numpy as np

import contract as C

ROOT = Path(__file__).resolve().parent
LIB_PATH = ROOT / 'fw' / 'host' / 'build' / 'libfranka_mcu.so'

PROTOCOL_VERSION = 1
OP = {'PROBE': 0, 'OPEN': 1, 'HEARTBEAT': 2, 'BEGIN': 3, 'PART': 4, 'COMMIT': 5, 'PULL': 6, 'FEEDBACK': 7,
      'ABORT': 8, 'RESUME': 9}
STATE = {0: 'HOLD', 1: 'READY', 2: 'EXECUTING'}
HOLD_REASON = {0: '', 1: 'BOOT', 2: 'ABORT', 3: 'HEARTBEAT_TIMEOUT', 4: 'OUTBOX_OVERFLOW'}
CODE_NAME = {0: 'OK', **{num: name for name, num in C.REJECT_CODES.items()}}
HEADER = 9
MAX_POINTS_PER_PART = 4
MAX_RESPONSE = 24
FORWARD_LIMIT = 20   # points pulled from the MCU but not yet in the simulation (1 s at 20 Hz); above this -> both sides stop safely


# ---------- integers on the wire ----------

def to_wire(points: np.ndarray) -> np.ndarray:
    """(N,7) metres/rad/[-1,1] -> int32: µm, µrad, gripper in thousandths."""
    pts = np.asarray(points, dtype=np.float64)
    out = np.empty(pts.shape, dtype=np.int64)
    out[:, :6] = np.rint(pts[:, :6] * 1e6)
    out[:, 6] = np.rint(np.clip(pts[:, 6], -1.0, 1.0) * 1000)
    if np.any(np.abs(out) > 2**31 - 1):
        raise ValueError('value does not fit int32 on the wire')
    return out.astype(np.int32)


def from_wire(p) -> np.ndarray:
    p = np.asarray(p, dtype=np.float64)
    return np.concatenate([p[:6] * 1e-6, p[6:7] * 1e-3])


def crc32_points(wire: np.ndarray) -> int:
    import zlib
    crc = zlib.crc32(np.ascontiguousarray(wire, dtype='<i4').tobytes())
    return crc - 2**32 if crc >= 2**31 else crc        # sent as signed int32


def pose6(obs_robot_state: dict) -> np.ndarray:
    pos = np.asarray(obs_robot_state['eef_pos'], dtype=np.float64)
    rot = C.matrix_to_axis_angle(obs_robot_state['eef_mat'])
    return np.concatenate([pos, rot])


class McuError(RuntimeError):
    pass


# ---------- fake MCU: the real firmware core running on the laptop ----------

class FakeMcu:
    """Looks like the STM32 from the IQ8 side: one RPC function + its own tick thread (like loop() in the sketch)."""

    def __init__(self, lib_path: Path = LIB_PATH, tick_ms: float = 2.0, rpc_latency_s: float = 0.0):
        if not lib_path.exists():
            raise McuError(f'{lib_path} not found: build it with `bash fw/host/build.sh`')
        lib = ctypes.CDLL(str(lib_path))
        lib.mcu_new.restype = ctypes.c_void_p
        lib.mcu_free.argtypes = [ctypes.c_void_p]
        lib.mcu_dispatch.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32), ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_int32), ctypes.c_uint32]
        lib.mcu_dispatch.restype = ctypes.c_int
        lib.mcu_tick.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.mcu_get_limits.argtypes = [ctypes.POINTER(ctypes.c_int32)]
        lib.mcu_get_constants.argtypes = [ctypes.POINTER(ctypes.c_int32)]
        lib.mcu_crc32.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.c_int]
        lib.mcu_crc32.restype = ctypes.c_uint32
        self.lib = lib
        self.h = ctypes.c_void_p(lib.mcu_new())
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.rpc_latency_s = rpc_latency_s
        self.frozen = False            # test: simulates a frozen MCU (no tick, no reply)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, args=(tick_ms / 1000,), daemon=True, name='fake-mcu')
        self._thread.start()

    def now_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000) & 0xFFFFFFFF

    def _loop(self, period):
        while not self._stop.wait(period):
            if not self.frozen:
                with self.lock:
                    self.lib.mcu_tick(self.h, self.now_ms())

    def call(self, request: list[int], timeout: float = 1.0) -> list[int]:
        if self.frozen:
            time.sleep(timeout)
            raise McuError('MCU did not reply (frozen)')
        if self.rpc_latency_s:
            time.sleep(self.rpc_latency_s)
        req = (ctypes.c_int32 * len(request))(*request)
        resp = (ctypes.c_int32 * MAX_RESPONSE)()
        with self.lock:
            n = self.lib.mcu_dispatch(self.h, req, len(request), resp, self.now_ms())
        return list(resp[:n])

    def limits(self) -> list[int]:
        out = (ctypes.c_int32 * 13)()
        self.lib.mcu_get_limits(out)
        return list(out)

    def constants(self) -> list[int]:
        out = (ctypes.c_int32 * 8)()
        self.lib.mcu_get_constants(out)
        return list(out)

    def crc32(self, wire: np.ndarray) -> int:
        arr = np.ascontiguousarray(wire, dtype=np.int32)
        return self.lib.mcu_crc32(arr.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)), len(arr))

    def close(self):
        self._stop.set()
        self._thread.join(timeout=1)
        if self.h:
            self.lib.mcu_free(self.h)
            self.h = None


# ---------- gateway on the IQ8 ----------

class McuGateway:
    """Connects the runner, the MCU and the simulation. Runs in the same process as the runner on the IQ8.

    - submit(): splits a chunk into BEGIN + PART(<=4 points) + COMMIT; the MCU accepts only if the whole chunk is valid.
    - pump thread: PULLs the MCU outbox every ~5 ms and forwards each point to the simulation (SETPOINT).
    - If the MCU HOLDs or the simulation rejects a point: the gateway sends ABORT to the other side and stops (fail-safe).
    """

    def __init__(self, link, mcu_call: Callable[[list[int]], list[int]], poll_s: float = 0.005,
                 trace: Callable[..., None] | None = None):
        self.link = link
        self.call = mcu_call
        self.poll_s = poll_s
        self.trace = trace or (lambda **_: None)
        self.epoch = 0
        self.obs_for_seq: dict[int, int] = {}
        self.error: str | None = None
        self.forwarded = 0
        self.last_probe: dict | None = None
        self.chunks_ok = 0
        self.chunks_rejected = 0
        self.episode_ended = None
        self.mcu_state = 'HOLD'
        self.mcu_hold_reason = 'BOOT'
        self._stop = threading.Event()
        self._pump: threading.Thread | None = None
        self._forwarder: threading.Thread | None = None
        self._cv = threading.Condition()
        self._fwd: deque = deque()
        self.forward_ms: list[float] = []     # from the pull to the simulation ACK
        self.max_forward_queue = 0

    # -- RPC with header check --
    def rpc(self, op: str, *fields: int) -> list[int]:
        epoch = 0 if op == 'PROBE' else self.epoch
        req = [PROTOCOL_VERSION, OP[op], epoch, *[int(f) for f in fields]]
        resp = self.call(req)
        if len(resp) < HEADER or resp[0] != PROTOCOL_VERSION:
            raise McuError(f'bad reply to {op}: {resp}')
        if op not in ('PROBE',) and resp[1] == 0 and resp[3] != self.epoch:
            raise McuError(f'epoch mismatch in reply to {op}: {resp[3]} != {self.epoch}')
        self.mcu_state = STATE.get(resp[2], str(resp[2]))
        self.mcu_hold_reason = HOLD_REASON.get(resp[4], str(resp[4]))
        self._last_hdr = resp[:HEADER]
        return resp

    # -- STM32 status for the dashboard (MCU_STATUS, display only; send errors are ignored) --
    def report(self, event: str = '', **extra) -> None:
        hdr = getattr(self, '_last_hdr', None)
        msg = {'state': self.mcu_state, 'hold_reason': self.mcu_hold_reason,
               'chunks_ok': self.chunks_ok, 'chunks_rejected': self.chunks_rejected, **extra}
        if hdr is not None:
            msg['accepted_seq'], msg['completed_seq'] = int(hdr[5]), int(hdr[6])
        if self.last_probe:
            msg['firmware'] = int(self.last_probe['firmware'])
        if event:
            msg['event'] = event
        try:
            self.link._exchange(self.link.ctx('MCU_STATUS', **msg), timeout=2)
        except Exception:  # noqa: BLE001
            pass

    def probe(self) -> dict:
        r = self.rpc('PROBE')
        self.last_probe = {'state': STATE.get(r[2]), 'hold_reason': HOLD_REASON.get(r[4], str(r[4])),
                           'firmware': r[HEADER], 'uptime_ms': r[HEADER + 1],
                           'emitted': r[HEADER + 2], 'rejected': r[HEADER + 3]}
        self.report(f'PROBE firmware {r[HEADER]}: {self.last_probe["state"]}'
                    + (f' ({self.last_probe["hold_reason"]})' if self.last_probe['hold_reason'] else ''))
        return self.last_probe

    def open(self, base_pos, pose) -> None:
        self.stop_pump()
        self.epoch = secrets.randbelow(2**31 - 2) + 1
        base = np.rint(np.asarray(base_pos, dtype=np.float64) * 1e6).astype(np.int64)
        p = np.rint(np.asarray(pose, dtype=np.float64) * 1e6).astype(np.int64)
        r = self.rpc('OPEN', *base.tolist(), *p.tolist())
        if r[1] != 0:
            raise McuError(f'OPEN refused: {CODE_NAME.get(r[1], r[1])}')
        self.error = None
        self.episode_ended = None
        self.obs_for_seq.clear()
        self._fwd.clear()
        self.forward_ms.clear()
        self.max_forward_queue = 0
        self._stop.clear()
        self._forwarder = threading.Thread(target=self._forward_loop, daemon=True, name='mcu-forward')
        self._forwarder.start()
        self._pump = threading.Thread(target=self._pump_loop, daemon=True, name='mcu-pump')
        self._pump.start()
        self.trace(event='mcu_open', epoch=self.epoch)
        self.report('OPEN → READY')

    def feedback(self, pose) -> None:
        p = np.rint(np.asarray(pose, dtype=np.float64) * 1e6).astype(np.int64)
        self.rpc('FEEDBACK', *p.tolist())

    def submit(self, points: np.ndarray, seq: int, obs_id: int) -> tuple[str, dict]:
        """Send a chunk; returns ('OK', info) or (reject code, info). Never resends after an unclear error."""
        code, info = self._submit(points, seq, obs_id)
        if code == 'OK':
            self.chunks_ok += 1
            self.report(f'CHUNK {seq}: STM32 accepted ({info["rpc_calls"]} RPC, {info.get("submit_ms")} ms)',
                        submit_ms=info.get('submit_ms', 0.0), rpc_calls=info['rpc_calls'])
        else:
            self.chunks_rejected += 1
            self.report(f'CHUNK {seq}: STM32 REJECTED {code}', last_reject=code, rpc_calls=info['rpc_calls'])
        return code, info

    def _submit(self, points: np.ndarray, seq: int, obs_id: int) -> tuple[str, dict]:
        wire = to_wire(points)
        info = {'parts': 0, 'rpc_calls': 0}
        t = time.monotonic()
        r = self.rpc('BEGIN', seq, obs_id & 0x7FFFFFFF, len(wire), crc32_points(wire))
        info['rpc_calls'] += 1
        if r[1] != 0:
            return CODE_NAME.get(r[1], str(r[1])), info
        for off in range(0, len(wire), MAX_POINTS_PER_PART):
            part = wire[off:off + MAX_POINTS_PER_PART]
            r = self.rpc('PART', seq, off, len(part), *part.reshape(-1).tolist())
            info['parts'] += 1
            info['rpc_calls'] += 1
            if r[1] != 0:
                return CODE_NAME.get(r[1], str(r[1])), info
        self.obs_for_seq[seq] = obs_id
        r = self.rpc('COMMIT', seq)
        info['rpc_calls'] += 1
        info['submit_ms'] = round((time.monotonic() - t) * 1000, 2)
        if r[1] != 0:
            self.obs_for_seq.pop(seq, None)
            return CODE_NAME.get(r[1], str(r[1])), info
        return 'OK', info

    def abort(self, why: str = '') -> None:
        prev = self.mcu_state
        try:
            self.rpc('ABORT')
        except Exception:  # noqa: BLE001
            return
        if prev != 'HOLD':                   # tell the dashboard when the STM32 really goes to HOLD
            self.report(f'{why or "Episode ended"} → gateway ABORT, STM32 HOLD')

    def _fail(self, reason: str, *, abort_sim: bool, abort_mcu: bool):
        if self.error is None:
            self.error = reason
            self.trace(event='gateway_fail', reason=reason)
            if abort_mcu:
                self.abort(f'Fault: {reason[:40]}')
            if abort_sim:
                try:
                    self.link.command('ABORT')
                except Exception:  # noqa: BLE001
                    pass
        self._stop.set()

    def _pump_loop(self):
        """Only pulls the MCU outbox (Bridge). Never waits for the simulation: the STM32 goes to HOLD with OUTBOX_OVERFLOW only
        when the IQ8 process itself stops pulling, not because the USB link to the laptop is slow (seen on the board, 26 Nov)."""
        while not self._stop.is_set():
            try:
                while True:
                    r = self.rpc('PULL')
                    if r[2] == 0:   # MCU HOLD
                        if self.episode_ended is not None or self._stop.is_set():
                            return  # the gateway itself aborted the MCU because the episode ended: not a fault
                        self.report(f'STM32 went to HOLD: {self.mcu_hold_reason}')   # before ABORT to the simulation
                        self._fail(f'MCU HOLD ({self.mcu_hold_reason})', abort_sim=True, abort_mcu=False)
                        return
                    if r[HEADER] == 0:
                        break
                    with self._cv:
                        self._fwd.append((time.monotonic(), r[HEADER + 1:HEADER + 12]))
                        waiting = len(self._fwd)
                        self._cv.notify()
                    self.max_forward_queue = max(self.max_forward_queue, waiting)
                    if waiting > FORWARD_LIMIT:
                        self._fail(f'simulation link too slow: {waiting} setpoints waiting (> {FORWARD_LIMIT})',
                                   abort_sim=True, abort_mcu=True)
                        return
            except Exception as exc:  # noqa: BLE001
                self._fail(f'{type(exc).__name__}: {exc}', abort_sim=True, abort_mcu=True)
                return
            self._stop.wait(self.poll_s)

    def _forward_loop(self):
        """Forwards the pulled points to the simulation (SETPOINT), in order."""
        while True:
            with self._cv:
                while not self._fwd and not self._stop.is_set():
                    self._cv.wait(0.1)
                if self._stop.is_set():
                    return
                pulled_at, item = self._fwd.popleft()
            seq, index, last, mcu_ms = item[:4]
            point = from_wire(item[4:11])
            msg = self.link.ctx('SETPOINT', sequence_id=seq, index=index, last=bool(last),
                                point=np.round(point, 7).tolist(), mcu_ms=mcu_ms)
            if index == 0:
                msg['obs_id'] = int(self.obs_for_seq.get(seq, -1))
            try:
                reply = self.link._exchange(msg)
            except Exception as exc:  # noqa: BLE001
                self._fail(f'{type(exc).__name__}: {exc}', abort_sim=False, abort_mcu=True)
                return
            self.forward_ms.append((time.monotonic() - pulled_at) * 1000)
            if reply.get('code') == 'EPISODE_ENDED':
                # The episode ended (SUCCESS/TIMEOUT) in the middle of a chunk: stop the MCU, not a fault.
                self.episode_ended = reply.get('status', True)
                self.abort(f'Episode {self.episode_ended}')
                self.trace(event='episode_ended', status=self.episode_ended)
                self._stop.set()
                return
            if reply.get('type') != 'ACK':
                self._fail(f'simulation rejected setpoint ({seq},{index}): {reply.get("code")} '
                           f'{reply.get("reason")}', abort_sim=False, abort_mcu=True)
                return
            self.forwarded += 1

    def forward_stats(self) -> dict:
        xs = sorted(self.forward_ms)
        if not xs:
            return {'n': 0, 'max_queue': self.max_forward_queue}
        return {'n': len(xs), 'median_ms': round(xs[len(xs) // 2], 2), 'p95_ms': round(xs[int(0.95 * (len(xs) - 1))], 2),
                'max_ms': round(xs[-1], 2), 'max_queue': self.max_forward_queue}

    def stop_pump(self):
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        if self._forwarder is not None and self._forwarder is not threading.current_thread():
            self._forwarder.join(timeout=2)
        self._forwarder = None
        if self._pump is not None and self._pump is not threading.current_thread():
            self._pump.join(timeout=2)
        self._pump = None
