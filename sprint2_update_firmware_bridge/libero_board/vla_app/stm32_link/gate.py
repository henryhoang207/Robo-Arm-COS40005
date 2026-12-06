"""STM32 gate for the VLA NPU app: every 30-point X-VLA (Franka) chunk must be checked by the franka_mcu firmware.

    laptop --TCP 8766--> X-VLA on the NPU --chunk 30x7--> [this gate] --Bridge/RPC--> STM32H5F5 (franka_mcu)
    laptop <------------ original chunk, unchanged ------ OK <------------ accepts / rejects the whole chunk

- STM32 REJECTS  -> the laptop gets {"ok": false, "error": "STM32 ..."}; the chunk never reaches the simulation ("if_rejected").
- STM32 ACCEPTS  -> the laptop gets the chunk at once; in parallel the STM32 replays it at 20 Hz and this gate pulls each
                    point back to compare it and measure the pace. The laptop simulation does NOT use the replayed points.
- No STM32 reply -> pass the chunk and log it, X-VLA keeps running ("if_unavailable": "pass"), or block it ("block").

Not used for SmolVLA/SO-101 or the benchmark button on the :8080 page (the benchmark uses a fake zero pose).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))          # mcu_link.py and contract.py are next to this file
from mcu_link import McuError, McuGateway, pose6  # noqa: E402

RETRY_S = 10.0       # after losing the STM32: wait this long before trying again, so that not every chunk is slowed down


def log(msg: str) -> None:
    print(f'[stm32] {msg}', flush=True)


class ChunkRejected(RuntimeError):
    pass


def bridge_call():
    from arduino.app_utils import Bridge
    lock = threading.Lock()             # the PULL thread and the submit thread never call Bridge at the same time

    def call(request, timeout=1.0):
        with lock:
            return list(Bridge.call('franka_mcu_v1', request, timeout=timeout))
    return call


class Playback:
    """Acts as the McuGateway 'link': receives each point the STM32 emits, compares it with the sent chunk and times it."""

    def __init__(self):
        self.expected = np.zeros((0, 7))
        self.times: list[float] = []
        self.mismatch = 0
        self.last: dict | None = None

    def start(self, points) -> None:
        self.expected, self.times, self.mismatch = np.asarray(points, dtype=np.float64), [], 0

    def ctx(self, type_, **fields):
        return {'type': type_, **fields}

    def command(self, *_):
        return {'type': 'ACK'}

    def _exchange(self, msg, timeout=None):
        if msg['type'] != 'SETPOINT':
            return {'type': 'ACK'}
        self.times.append(time.monotonic())
        want = self.expected[msg['index']].copy()
        want[6] = np.clip(want[6], -1, 1)
        tol = [2e-6] * 6 + [1e-3]       # rounding to µm / µrad / thousandths on the wire
        self.mismatch += int(np.any(np.abs(np.asarray(msg['point']) - want) > tol))
        if not msg['last']:
            return {'type': 'ACK'}
        gaps = np.diff(self.times) * 1000
        self.last = {'points': len(self.times), 'mismatch': self.mismatch,
                     'gap_median_ms': round(float(np.median(gaps)), 1) if len(gaps) else None,
                     'gap_max_ms': round(float(np.max(gaps)), 1) if len(gaps) else None}
        log(f'STM32 finished playing {self.last["points"]} points, {self.mismatch} mismatches, '
            f'{self.last["gap_median_ms"]} ms between points (median)')
        return {'type': 'DONE', 'code': 'EPISODE_ENDED', 'status': 'chunk finished'}   # gateway ABORT -> STM32 HOLD


class Stm32Gate:
    def __init__(self, cfg: dict, call=None):
        self.cfg = cfg
        self.lock = threading.Lock()
        self._call = call
        self.gw: McuGateway | None = None
        self.play = Playback()
        self.available = False
        self.error: str | None = 'not connected yet'
        self.retry_at = 0.0
        self.ok = self.rejected = self.unchecked = self.seq = 0
        self.last_reject: str | None = None
        self.last_ms: float | None = None

    # -- connection --
    def _connect(self) -> None:
        """Call with the lock held. Raises if the STM32 cannot be used yet."""
        if self.available:
            return
        if time.monotonic() < self.retry_at:
            raise McuError(self.error or 'STM32 not ready')
        if self.gw is None:
            self.gw = McuGateway(self.play, self._call or bridge_call(), trace=self._trace)
        p = self.gw.probe()
        self.available, self.error = True, None
        log(f'connected: firmware {p["firmware"]}, state {p["state"]} {p["hold_reason"]}')

    def _trace(self, **e) -> None:
        if e.get('event') == 'gateway_fail':
            log(f'playback stopped early: {e.get("reason")}')

    def _lost(self, exc: Exception) -> None:
        self.available, self.error = False, f'{type(exc).__name__}: {exc}'
        self.retry_at = time.monotonic() + RETRY_S
        log(f'STM32 NOT REACHABLE: {self.error}')

    def connect(self) -> None:
        with self.lock:
            try:
                self._connect()
            except Exception as exc:  # noqa: BLE001
                self._lost(exc)

    # -- check one chunk --
    def check(self, points, eef_pos, eef_mat) -> float | None:
        """Returns the STM32 check time in ms; None if passed without a check. Raises ChunkRejected if the chunk is blocked."""
        with self.lock:
            self.last_ms = None
            t = time.monotonic()
            try:
                code = self._submit(np.asarray(points, dtype=np.float64), eef_pos, eef_mat)
            except Exception as exc:  # noqa: BLE001
                if self.available or time.monotonic() >= self.retry_at:
                    self._lost(exc)
                self.unchecked += 1
                if self.cfg.get('if_unavailable', 'pass') == 'block':
                    raise ChunkRejected(f'STM32 unavailable: {self.error}') from exc
                return None
            self.last_ms = round((time.monotonic() - t) * 1000, 1)
            if code == 'OK':
                self.ok += 1
                log(f'chunk {self.seq}: STM32 ACCEPTED ({self.last_ms} ms)')
                return self.last_ms
            self.rejected += 1
            self.last_reject = code
            log(f'chunk {self.seq}: STM32 REJECTED {code} ({self.last_ms} ms)')
            if self.cfg.get('if_rejected', 'block') == 'block':
                raise ChunkRejected(f'STM32 rejected the action chunk: {code}')
            return self.last_ms

    def _submit(self, pts, eef_pos, eef_mat) -> str:
        self._connect()
        self.seq += 1
        if not np.all(np.isfinite(pts)):
            return 'NOT_FINITE'
        gw = self.gw
        try:
            gw.open(self.cfg['base_pos_m'], pose6({'eef_pos': eef_pos, 'eef_mat': eef_mat}))   # new session, stops the old chunk
        except McuError as exc:
            if str(exc).startswith('OPEN refused: '):
                return str(exc)[len('OPEN refused: '):] + ' (start pose)'
            raise
        self.play.start(pts)
        try:
            code, _ = gw.submit(pts, self.seq, self.seq)
        except Exception:
            gw.stop_pump()
            raise
        if code != 'OK':
            gw.stop_pump()
            gw.abort()
        return code

    def status(self) -> dict:
        gw = self.gw
        return {'available': self.available, 'error': self.error,
                'firmware': (gw.last_probe or {}).get('firmware') if gw else None,
                'state': gw.mcu_state if gw and self.available else None,
                'hold_reason': gw.mcu_hold_reason if gw and self.available else None,
                'chunks_accepted': self.ok, 'chunks_rejected': self.rejected, 'chunks_unchecked': self.unchecked,
                'last_reject': self.last_reject, 'last_check_ms': self.last_ms, 'last_playback': self.play.last,
                'if_rejected': self.cfg.get('if_rejected', 'block'),
                'if_unavailable': self.cfg.get('if_unavailable', 'pass')}


class GatedEngine:
    """Same as the X-VLA engine, but each chunk must pass the STM32 before it goes back to the laptop."""

    def __init__(self, engine, gate: Stm32Gate):
        self._engine, self._gate = engine, gate

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def infer_chunk(self, v0_u8, v1_u8, task_text, eef_pos, eef_mat, **kw):
        env7, timings = self._engine.infer_chunk(v0_u8, v1_u8, task_text, eef_pos, eef_mat, **kw)
        ms = self._gate.check(env7, eef_pos, eef_mat)
        return env7, (timings if ms is None else {**timings, 'stm32_ms': ms})


def attach(xvla_main, cfg: dict | None = None, call=None) -> None:
    """Puts the gate on the xvla_main TCP path (:8766) without editing that file. /api/status gets an extra "stm32" section."""
    cfg = cfg or json.loads((HERE / 'config.json').read_text(encoding='utf8'))
    if not cfg.get('enabled', True):
        log('disabled in stm32_link/config.json')
        return
    serve = xvla_main.run_tcp_server

    def run_tcp_server(engine, port=8766):
        gate = Stm32Gate(cfg, call)
        base_status = engine.status_dict
        engine.status_dict = lambda: {**base_status(), 'stm32': gate.status()}
        threading.Thread(target=gate.connect, daemon=True, name='stm32-probe').start()
        serve(GatedEngine(engine, gate), port=port)

    xvla_main.run_tcp_server = run_tcp_server
