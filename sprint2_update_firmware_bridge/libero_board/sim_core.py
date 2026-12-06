"""Lõi simulation board mode cho LIBERO/Franka: phiên, lượt chạy, hàng đợi chunk, HOLD, chấm kết quả.

Không import LIBERO. Backend thật (libero_backend.py) hoặc giả (fake_backend.py) được truyền vào, nên toàn bộ
logic ở đây test được không cần GPU. Server (server.py) gọi tick() ở 20 Hz và chuyển lệnh TCP vào command().
"""
from __future__ import annotations

from collections import OrderedDict, deque
import json
import math
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Protocol

import numpy as np

import contract as C


class Backend(Protocol):
    def reset(self, suite: str, task_id: int, init_state: int, seed: int) -> tuple[dict, dict]: ...
    def step(self, action: np.ndarray) -> tuple[dict, bool]: ...
    def close(self) -> None: ...


class ThreadBoundBackend:
    """Chạy MỌI lệnh gọi backend trên một luồng riêng duy nhất.

    Bắt buộc với LIBERO: context OpenGL/EGL của renderer gắn với luồng đã tạo ra nó. Nếu RESET chạy ở luồng TCP
    còn step() chạy ở luồng điều khiển, trạng thái robot vẫn đúng nhưng ẢNH sai (đo 23/11: lệch trung bình
    ~32/255 mỗi pixel) và model nhìn ảnh sai sẽ ra lệnh nhảy 0,3 m.
    """

    def __init__(self, backend):
        from concurrent.futures import ThreadPoolExecutor
        self.backend = backend
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='backend')

    def reset(self, *args):
        return self.pool.submit(self.backend.reset, *args).result()

    def step(self, action):
        return self.pool.submit(self.backend.step, action).result()

    def close(self):
        try:
            self.pool.submit(self.backend.close).result()
        finally:
            self.pool.shutdown(wait=True)


DEFAULT_TASK = {'suite': 'libero_object', 'task_id': 0, 'init_state': 0, 'seed': 1000}
SUITES = ('libero_spatial', 'libero_object', 'libero_goal', 'libero_10', 'libero_90')


def _now() -> float:
    return time.monotonic()


class Simulation:
    def __init__(self, backend: Backend, *, mode: str = 'lockstep', limits: dict | None = None,
                 heartbeat_timeout_s: float = 2.0, queue_capacity: int = 2, max_steps: int = 800,
                 log_dir: Path | None = None, clock=_now):
        assert mode in ('lockstep', 'realtime')
        self.backend = backend if isinstance(backend, ThreadBoundBackend) else ThreadBoundBackend(backend)
        self.mode = mode
        self.limits = {**C.DEFAULT_LIMITS, **(limits or {})}
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self.queue_capacity = queue_capacity
        self.default_max_steps = max_steps
        self.log_dir = log_dir
        self.clock = clock
        self.lock = threading.RLock()
        self.session_id: str | None = None
        self.session_peer = ''
        self.session_path = 'direct'     # 'direct' (ACTION_CHUNK) | 'mcu' (SETPOINT từ STM32)
        self.session_mcu = ''            # gateway tự khai: 'emulated' (MCU giả) | 'stm32' — chỉ để ghi log
        self.last_heartbeat = 0.0
        self.operator_watch = False      # Backend đang giám sát? Nếu có mà mất heartbeat -> HOLD OPERATOR_LOST
        self.operator_last = 0.0
        self.operator_timeout_s = 5.0
        self.metrics = {'steps_executed': 0, 'chunks_accepted': 0, 'chunks_completed': 0,
                        'setpoints_accepted': 0, 'max_stream_points': 0, 'rejected': 0, 'reject_codes': {}}
        self._log = None
        self._obs_id = -1
        self.resetting = False           # Backend đang dựng lại scene (operator reset, 3–15 s)
        self.stop_after_reset = False    # Backend bấm Stop trong lúc đang dựng scene
        self.armed = False               # Backend đã bấm Start cho lượt hiện tại (runner chế độ chờ đợi cờ này)
        self._reset_stm32_panel()
        self._reset_locked(dict(DEFAULT_TASK), reason='startup')

    # ---------- bảng STM32 (chỉ để hiển thị, không ảnh hưởng điều khiển) ----------

    def _reset_stm32_panel(self):
        self._mcu_points: deque = deque(maxlen=301)   # (seq, index, mcu_ms theo lịch, giờ server nhận)
        self.mcu_status: dict = {}                     # MCU_STATUS mới nhất do gateway gửi
        self.mcu_events: deque = deque(maxlen=8)       # các thay đổi gần nhất: nhận/từ chối chunk, HOLD

    def _cmd_mcu_status(self, obj: dict) -> dict:
        """MCU_STATUS (v1.1, tuỳ chọn): gateway báo trạng thái STM32 để dashboard hiển thị. Không đổi điều khiển."""
        allowed = {'state': str, 'hold_reason': str, 'firmware': int, 'accepted_seq': int, 'completed_seq': int,
                   'chunks_ok': int, 'chunks_rejected': int, 'last_reject': str, 'event': str,
                   'submit_ms': (int, float), 'rpc_calls': int}
        status = {}
        for key, typ in allowed.items():
            if key in obj:
                if not isinstance(obj[key], typ) or isinstance(obj[key], bool):
                    raise C.ContractError('BAD_MESSAGE', f'MCU_STATUS.{key} has the wrong type')
                status[key] = obj[key] if not isinstance(obj[key], str) else obj[key][:60]
        status['received_unix'] = round(time.time(), 3)
        self.mcu_status = {**self.mcu_status, **status}
        if status.get('event'):
            self.mcu_events.appendleft({'t': time.strftime('%H:%M:%S'), 'event': status['event']})
            self._event('mcu_status', **{k: v for k, v in status.items() if k != 'received_unix'})
        return {'type': 'ACK', 'command': 'MCU_STATUS', **self._brief()}

    def stm32_panel(self) -> dict:
        """Nhịp lệnh, chỉ giữa các điểm liền nhau của cùng chunk.

        timing: khoảng cách ĐO ĐƯỢC lúc lệnh tới server (đồng hồ laptop; gồm cả Bridge + gateway + USB-C).
        schedule_ms: lịch đặt sẵn trong firmware. mcu_ms là giờ hẹn phát, KHÔNG phải giờ phát thật, nên hiệu của nó
        luôn bằng 50 ms theo thiết kế: không được dùng làm bằng chứng về độ đều của nhịp.
        """
        pts = list(self._mcu_points)
        pairs = [(a, b) for a, b in zip(pts, pts[1:]) if b[0] == a[0] and b[1] == a[1] + 1][-100:]
        gaps = [round((b[3] - a[3]) * 1000, 1) for a, b in pairs]
        timing = None
        if gaps:
            s = sorted(gaps)
            timing = {'n': len(s), 'median_ms': s[len(s) // 2], 'min_ms': s[0], 'max_ms': s[-1],
                      'rate_hz': round(1000 / s[len(s) // 2], 2) if s[len(s) // 2] else None,
                      'recent_ms': gaps[-30:]}
        return {'path': self.session_path if self.session_id is not None else None,
                'source': self.session_mcu if self.session_id is not None else '',
                'setpoints': self.metrics['setpoints_accepted'], 'timing': timing,
                'schedule_ms': ((pairs[-1][1][2] - pairs[-1][0][2]) & 0xFFFFFFFF) if pairs else None,
                'last_mcu_ms': pts[-1][2] if pts else None, 'status': self.mcu_status,
                'events': list(self.mcu_events)}

    # ---------- lượt chạy ----------

    def _reset_locked(self, task: dict, reason: str):
        obs, info = self.backend.reset(task['suite'], task['task_id'], task['init_state'], task['seed'])
        self._install_run(task, obs, info, reason)

    def _install_run(self, task: dict, obs: dict, info: dict, reason: str):
        if self._log:
            self._log.close()
            self._log = None
        self.armed = False
        self.task = {**task, 'description': info.get('task_description', '')}
        self.base_pos = np.asarray(info.get('base_pos', [0, 0, 0]), dtype=np.float64)
        self.max_steps = int(info.get('max_steps') or self.default_max_steps)
        self.run_id = secrets.token_hex(8)
        self.status = 'READY'
        self.end_reason = ''
        self.step_count = 0
        self.queue: deque[C.Chunk] = deque()
        self.current: C.Chunk | None = None
        self.index = 0
        self.last_accepted = -1
        self.last_started = -1
        self.last_completed = -1
        self.hold_latched = False
        self.hold_reason = ''
        self.hold_action: np.ndarray | None = None
        self.stream: deque[dict] = deque()      # SETPOINT chờ chạy (đường MCU)
        self.last_setpoint = (-1, -1)            # (sequence_id, index) đã nhận gần nhất
        self.last_setpoint_point: np.ndarray | None = None
        self._obs_times: OrderedDict[int, int] = OrderedDict()   # obs_id -> step_count
        self._publish(obs)
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self._log = open(self.log_dir / f'{self.run_id}.jsonl', 'a', encoding='utf8')
        self._event('run_start', reason=reason, task=self.task, base_pos=self.base_pos.tolist(),
                    max_steps=self.max_steps, mode=self.mode, limits=self.limits, contract=C.CONTRACT)

    def _publish(self, obs: dict):
        self._obs_id += 1
        self.obs = obs
        self.obs_wall = time.time()
        self._obs_times[self._obs_id] = self.step_count
        while len(self._obs_times) > 400:
            self._obs_times.popitem(last=False)

    def _event(self, kind: str, **data):
        if self._log:
            rec = {'t_wall': round(time.time(), 4), 'event': kind, 'run_id': self.run_id,
                   'step': self.step_count, **data}
            self._log.write(json.dumps(rec, default=_jsonable) + '\n')
            self._log.flush()

    def _end(self, status: str, reason: str):
        if self.status in ('READY', 'RUNNING'):
            self.status = status
            self.end_reason = reason
            self.queue.clear()
            self.stream.clear()
            self.current = None
            self._event('episode_result', status=status, reason=reason, sim_time=self.sim_time)

    def _latch_hold(self, reason: str):
        if not self.hold_latched:
            self.hold_latched = True
            self.hold_reason = reason
            dropped = len(self.queue) + (1 if self.current is not None else 0)
            self.queue.clear()
            self.current = None
            dropped_points = len(self.stream)
            self.stream.clear()
            self._event('hold', reason=reason, dropped_chunks=dropped, dropped_setpoints=dropped_points)
        if self.status == 'RUNNING':
            self._end('ABORTED', reason)

    @property
    def sim_time(self) -> float:
        return self.step_count * C.DT

    # ---------- phiên ----------

    def _has_motion(self) -> bool:
        return bool(self.status == 'RUNNING' or self.queue or self.current is not None or self.stream)

    def open_session(self, peer: str = '', path: str = 'direct', mcu: str = '') -> str:
        with self.lock:
            if path not in C.PATHS:
                raise C.ContractError('BAD_MESSAGE', f'path must be one of {C.PATHS}')
            if not isinstance(mcu, str) or len(mcu) > 32:
                raise C.ContractError('BAD_MESSAGE', 'mcu must be a short string')
            if self.session_id is not None:
                raise C.ContractError('BUSY', 'Another controller session is active')
            self.session_id = secrets.token_hex(8)
            self.session_peer = peer
            self.session_path = path
            self.session_mcu = mcu if path == 'mcu' else ''
            self._reset_stm32_panel()
            self.last_heartbeat = self.clock()
            self._event('session_open', session_id=self.session_id, peer=peer, path=path, mcu=self.session_mcu)
            return self.session_id

    def close_session(self, session_id: str, reason: str = 'CONNECTION_LOST'):
        with self.lock:
            if session_id != self.session_id:
                return
            self.session_id = None
            self._event('session_close', session_id=session_id, reason=reason)
            if self._has_motion():
                self._latch_hold(reason)

    def heartbeat(self, session_id: str):
        with self.lock:
            if session_id == self.session_id:
                self.last_heartbeat = self.clock()

    def check_watchdog(self):
        with self.lock:
            if (self.session_id is not None and self.clock() - self.last_heartbeat > self.heartbeat_timeout_s
                    and self._has_motion() and not self.hold_latched):
                self._latch_hold('HEARTBEAT_TIMEOUT')
            if (self.operator_watch and self.clock() - self.operator_last > self.operator_timeout_s
                    and self.status == 'RUNNING' and not self.hold_latched):
                self._latch_hold('OPERATOR_LOST')

    # ---------- lệnh ----------

    def command(self, obj: Any, session_id: str) -> dict:
        received = time.perf_counter()      # trước khi đợi khoá: giờ lệnh tới nơi
        with self.lock:
            try:
                if not isinstance(obj, dict):
                    raise C.ContractError('BAD_MESSAGE', 'Expected a JSON object')
                kind = obj.get('type')
                if self.resetting:
                    raise C.ContractError('RESETTING', 'operator is rebuilding the scene; read STATE again')
                if kind == 'RESET':
                    return self._cmd_reset(obj, session_id)
                C.check_context(obj, self.run_id, session_id if session_id == self.session_id else '')
                if kind == 'ACTION_CHUNK':
                    if self.session_path != 'direct':
                        raise C.ContractError('WRONG_PATH', 'this session uses the MCU path; send SETPOINT')
                    return self._cmd_chunk(obj)
                if kind == 'SETPOINT':
                    if self.session_path != 'mcu':
                        raise C.ContractError('WRONG_PATH', 'SETPOINT needs a session opened with path "mcu"')
                    return self._cmd_setpoint(obj, received)
                if kind == 'MCU_STATUS':
                    if self.session_path != 'mcu':
                        raise C.ContractError('WRONG_PATH', 'MCU_STATUS needs a session opened with path "mcu"')
                    return self._cmd_mcu_status(obj)
                if kind == 'ABORT':
                    self._latch_hold('ABORT')
                    return {'type': 'ACK', 'command': 'ABORT', **self._brief()}
                if kind == 'RESUME':
                    if self.hold_latched:
                        self.hold_latched = False
                        self.hold_reason = ''
                        self._event('resumed')
                    return {'type': 'ACK', 'command': 'RESUME', **self._brief()}
                raise C.ContractError('BAD_MESSAGE', f'Unknown command type {kind!r}')
            except C.ContractError as exc:
                self.metrics['rejected'] += 1
                self.metrics['reject_codes'][exc.code] = self.metrics['reject_codes'].get(exc.code, 0) + 1
                self._event('rejected', code=exc.code, reason=exc.reason,
                            sequence_id=obj.get('sequence_id') if isinstance(obj, dict) else None)
                return exc.reply(**self._brief())

    def _cmd_reset(self, obj: dict, session_id: str) -> dict:
        if obj.get('contract') != C.CONTRACT:
            raise C.ContractError('BAD_CONTRACT', f'contract must be "{C.CONTRACT}"')
        if session_id != self.session_id or obj.get('session_id') != session_id:
            raise C.ContractError('STALE_SESSION', 'Wrong or old session_id')
        self._reset_locked(self._parse_task(obj), reason='RESET')
        return {'type': 'RESET_OK', **self._brief(), 'task': self.task,
                'base_pos': self.base_pos.tolist(), 'max_steps': self.max_steps}

    def _parse_task(self, obj: dict) -> dict:
        suite = obj.get('suite', self.task['suite'])
        if suite not in SUITES:
            raise C.ContractError('BAD_MESSAGE', f'suite must be one of {SUITES}')
        merged = {**self.task, **obj}
        task = {'suite': suite,
                'task_id': C._int(merged, 'task_id', 0, 89),
                'init_state': C._int(merged, 'init_state', 0, 49),
                'seed': C._int(merged, 'seed', 0, 2**32 - 1)}
        if suite != 'libero_90' and task['task_id'] > 9:
            raise C.ContractError('BAD_MESSAGE', 'task_id must be 0..9 for this suite')
        return task

    # ---------- lệnh của người vận hành (Backend Web Console, HTTP) ----------
    # Chỉ RESET / STOP / RESUME và heartbeat giám sát. Không gửi được chuyển động.

    def operator(self, action: str, obj: dict | None = None) -> dict:
        obj = obj or {}
        if action == 'reset':
            return self._operator_reset(obj)
        with self.lock:
            try:
                if not isinstance(obj, dict):
                    raise C.ContractError('BAD_MESSAGE', 'Expected a JSON object')
                if action == 'stop':
                    if self.resetting:
                        self.stop_after_reset = True      # áp dụng ngay khi scene dựng xong; không chờ
                    else:
                        self.armed = False
                        self._latch_hold('OPERATOR_STOP')
                elif self.resetting and action in ('start', 'resume'):
                    raise C.ContractError('RESETTING', 'scene is being rebuilt; wait until status is READY')
                elif action == 'start':
                    if self.hold_latched:
                        raise C.ContractError('HOLD_LATCHED', f'HOLD ({self.hold_reason}); send resume or reset')
                    if self.status not in ('READY', 'RUNNING'):
                        raise C.ContractError('EPISODE_ENDED', f'episode is {self.status}; send reset')
                    self.armed = True
                elif action == 'resume':
                    if self.status not in ('READY', 'RUNNING'):
                        raise C.ContractError('EPISODE_ENDED', f'episode is {self.status}; send reset')
                    if self.hold_latched:
                        self.hold_latched = False
                        self.hold_reason = ''
                        self._event('resumed', by='operator')
                elif action == 'heartbeat':
                    watch = obj.get('watch', True)
                    if type(watch) is not bool:
                        raise C.ContractError('BAD_MESSAGE', 'watch must be boolean')
                    if watch and not self.operator_watch:
                        self._event('operator_watch', on=True)
                    if not watch and self.operator_watch:
                        self._event('operator_watch', on=False)
                    self.operator_watch = watch
                    self.operator_last = self.clock()
                else:
                    raise C.ContractError('BAD_MESSAGE', f'unknown operator action {action!r}')
                if action != 'heartbeat':
                    self._event('operator', action=action)
                return self._operator_reply(action)
            except C.ContractError as exc:
                return {'ok': False, 'command': action, 'code': exc.code, 'code_num': C.REJECT_CODES[exc.code],
                        'reason': exc.reason, **self._brief()}

    def _operator_reply(self, action: str) -> dict:
        return {'ok': True, 'command': action, **self._brief(), 'end_reason': self.end_reason,
                'task': self.task, 'operator_watch': self.operator_watch}

    def _operator_reset(self, obj: dict) -> dict:
        """Dựng lại scene KHÔNG giữ khoá: trong lúc dựng, /api/state trả status RESETTING và Stop trả lời ngay."""
        with self.lock:
            try:
                if not isinstance(obj, dict):
                    raise C.ContractError('BAD_MESSAGE', 'Expected a JSON object')
                if self.resetting:
                    raise C.ContractError('RESETTING', 'a reset is already in progress')
                task = self._parse_task(obj)
            except C.ContractError as exc:
                return {'ok': False, 'command': 'reset', 'code': exc.code, 'code_num': C.REJECT_CODES[exc.code],
                        'reason': exc.reason, **self._brief()}
            if self.status == 'RUNNING':
                self._latch_hold('OPERATOR_RESET')       # lượt cũ dừng ngay, không chạy thêm điểm nào
            self.resetting = True
            self.stop_after_reset = False
            self.armed = False
        try:
            obs, info = self.backend.reset(task['suite'], task['task_id'], task['init_state'], task['seed'])
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                self.resetting = False
                self._latch_hold('RESET_FAILED')
                return {'ok': False, 'command': 'reset', 'code': 'BAD_MESSAGE', 'code_num': 1,
                        'reason': f'reset failed: {exc}', **self._brief()}
        with self.lock:
            self._install_run(task, obs, info, reason='OPERATOR_RESET')
            self.resetting = False
            if self.stop_after_reset:
                self.stop_after_reset = False
                self._latch_hold('OPERATOR_STOP')
            self._event('operator', action='reset')
            return self._operator_reply('reset')

    def _start_pose(self):
        last = self.queue[-1] if self.queue else self.current
        if last is not None:
            p = last.points[-1]
            return p[:3], p[3:6]
        return self.obs['eef_pos'], C.matrix_to_axis_angle(self.obs['eef_mat'])

    def _cmd_chunk(self, obj: dict) -> dict:
        if self.hold_latched:
            raise C.ContractError('HOLD_LATCHED', f'HOLD ({self.hold_reason}); send RESUME or RESET')
        if self.status not in ('READY', 'RUNNING'):
            raise C.ContractError('EPISODE_ENDED', f'episode is {self.status}; send RESET')
        chunk = C.parse_chunk(obj, last_sequence=self.last_accepted)
        obs_step = self._obs_times.get(chunk.obs_id)
        if obs_step is None:
            raise C.ContractError('STALE_OBSERVATION', 'obs_id is unknown for this run (old run or too old)')
        age = (self.step_count - obs_step) * C.DT
        if age > self.limits['max_obs_age_s']:
            raise C.ContractError('STALE_OBSERVATION', f'observation is {age:.2f} s (sim) old')
        pending = len(self.queue) + (1 if self.current is not None else 0)
        if pending >= self.queue_capacity:
            raise C.ContractError('QUEUE_FULL', f'{pending} chunk(s) already pending')
        start_pos, start_rot = self._start_pose()
        C.check_motion(chunk.points, base_pos=self.base_pos, start_pos=start_pos, start_rot=start_rot,
                       limits=self.limits)
        self.queue.append(chunk)
        self.last_accepted = chunk.sequence_id
        self.metrics['chunks_accepted'] += 1
        if self.status == 'READY':
            self.status = 'RUNNING'
        self._event('accepted', sequence_id=chunk.sequence_id, obs_id=chunk.obs_id, n=len(chunk.points),
                    obs_age_s=age, source=chunk.source, first=chunk.points[0], last=chunk.points[-1])
        return {'type': 'ACK', 'command': 'ACTION_CHUNK', 'sequence_id': chunk.sequence_id,
                'points': len(chunk.points), 'obs_age_s': round(age, 3), **self._brief()}

    def _cmd_setpoint(self, obj: dict, received: float) -> dict:
        """Một điểm do STM32 phát (đã qua kiểm tra của MCU). Server kiểm tra lại: hai lớp chặn."""
        if self.hold_latched:
            raise C.ContractError('HOLD_LATCHED', f'HOLD ({self.hold_reason}); send RESUME or RESET')
        if self.status not in ('READY', 'RUNNING'):
            raise C.ContractError('EPISODE_ENDED', f'episode is {self.status}; send RESET')
        sp = C.parse_setpoint(obj, last=self.last_setpoint)
        if sp['index'] == 0:
            obs_step = self._obs_times.get(sp['obs_id'])
            if obs_step is None:
                raise C.ContractError('STALE_OBSERVATION', 'obs_id is unknown for this run (old run or too old)')
            age = (self.step_count - obs_step) * C.DT
            if age > self.limits['max_obs_age_s']:
                raise C.ContractError('STALE_OBSERVATION', f'observation is {age:.2f} s (sim) old')
        if len(self.stream) >= C.STREAM_CAPACITY:
            raise C.ContractError('QUEUE_FULL', f'{len(self.stream)} setpoints already waiting')
        if self.last_setpoint_point is not None:
            prev_pos, prev_rot = self.last_setpoint_point[:3], self.last_setpoint_point[3:6]
        else:
            prev_pos, prev_rot = self.obs['eef_pos'], C.matrix_to_axis_angle(self.obs['eef_mat'])
        C.check_point(sp['point'], base_pos=self.base_pos, prev_pos=prev_pos, prev_rot=prev_rot,
                      limits=self.limits, first=sp['index'] == 0)
        self.stream.append(sp)
        self.metrics['max_stream_points'] = max(self.metrics['max_stream_points'], len(self.stream))
        self.last_setpoint = (sp['seq'], sp['index'])
        self.last_setpoint_point = sp['point']
        self.metrics['setpoints_accepted'] += 1
        self._mcu_points.append((sp['seq'], sp['index'], sp['mcu_ms'] & 0xFFFFFFFF, received))
        if sp['index'] == 0:
            self.last_accepted = sp['seq']
            self.metrics['chunks_accepted'] += 1
            self._event('accepted', sequence_id=sp['seq'], obs_id=sp['obs_id'], source='mcu', first=sp['point'])
        if self.status == 'READY':
            self.status = 'RUNNING'
        return {'type': 'ACK', 'command': 'SETPOINT', 'sequence_id': sp['seq'], 'index': sp['index'],
                'stream': len(self.stream), **self._brief()}

    # ---------- vòng điều khiển ----------

    def tick(self) -> bool:
        """Chạy tối đa một nhịp 20 Hz. Trả True nếu vật lý đã tiến thêm một bước.

        KHÔNG giữ self.lock trong lúc backend.step() (LIBERO ~45 ms/bước có render + ghi video): nếu giữ, mọi SETPOINT
        và GET_STATE phải đợi từng bước vật lý, đường MCU chỉ chuyển được ~11 điểm/s và STM32 HOLD vì
        OUTBOX_OVERFLOW (đo trên board 26/11). Chỉ một luồng gọi tick(); RESET giữa chừng được phát hiện qua run_id.
        """
        with self.lock:
            plan = None if self.resetting else self._plan_step()
            if plan is None:
                return False
            action, run_id, chunk, last_sp = plan
        obs, success = self.backend.step(np.asarray(action, dtype=np.float64))
        with self.lock:
            if self.run_id != run_id:          # RESET trong lúc bước: bỏ kết quả của lượt cũ
                return False
            self.step_count += 1
            self.metrics['steps_executed'] += 1
            self._publish(obs)
            if chunk is not None and self.current is chunk and self.index >= len(chunk.points):
                self.last_completed = chunk.sequence_id
                self.current = None
                self.metrics['chunks_completed'] += 1
                self._event('completed', sequence_id=chunk.sequence_id,
                            eef_pos=obs['eef_pos'], gripper_qpos=obs.get('gripper_qpos'))
            if last_sp is not None and not self.hold_latched:
                self.last_completed = last_sp['seq']
                self.metrics['chunks_completed'] += 1
                self._event('completed', sequence_id=last_sp['seq'], source='mcu', points=last_sp['index'] + 1,
                            eef_pos=obs['eef_pos'], gripper_qpos=obs.get('gripper_qpos'))
            if success:
                self._end('SUCCESS', 'TASK_SUCCESS')
            elif self.step_count >= self.max_steps:
                self._end('TIMEOUT', f'{self.max_steps} steps')
            return True

    def _plan_step(self):
        """(dưới lock) chọn điểm kế tiếp; trả (action, run_id, chunk đang chạy, setpoint cuối chunk) hoặc None."""
        if True:
            self.check_watchdog()
            if self.hold_latched or self.status != 'RUNNING':
                return None
            if self.current is None and self.queue:
                self.current = self.queue.popleft()
                self.index = 0
                self.last_started = self.current.sequence_id
                self._event('started', sequence_id=self.current.sequence_id)
            sp = None
            if self.current is not None:
                action = self.current.points[self.index]
                self.index += 1
                self.hold_action = action.copy()
            elif self.stream:
                sp = self.stream.popleft()
                action = sp['point']
                self.hold_action = action.copy()
                if sp['index'] == 0:
                    self.last_started = sp['seq']
                    self._event('started', sequence_id=sp['seq'], source='mcu')
            elif self.mode == 'realtime':
                if self.hold_action is None:
                    self.hold_action = np.concatenate([self.obs['eef_pos'],
                                                       C.matrix_to_axis_angle(self.obs['eef_mat']), [-1.0]])
                action = self.hold_action
            else:
                return None
            return (np.array(action, dtype=np.float64, copy=True), self.run_id, self.current,
                    sp if sp is not None and sp['last'] else None)

    # ---------- đọc trạng thái ----------

    def _brief(self) -> dict:
        return {'contract': C.CONTRACT, 'run_id': self.run_id,
                'status': 'RESETTING' if self.resetting else self.status, 'armed': self.armed,
                'hold_latched': self.hold_latched, 'hold_reason': self.hold_reason,
                'accepted_sequence': self.last_accepted, 'completed_sequence': self.last_completed,
                'step': self.step_count, 'obs_id': self._obs_id}

    def snapshot(self) -> dict:
        with self.lock:
            obs = self.obs
            return {
                **self._brief(),
                'mode': self.mode, 'control_hz': C.CONTROL_HZ,
                'session_active': self.session_id is not None, 'session_peer': self.session_peer,
                'end_reason': self.end_reason, 'sim_time': round(self.sim_time, 3), 'max_steps': self.max_steps,
                'task': self.task, 'base_pos': self.base_pos.tolist(),
                'started_sequence': self.last_started,
                'path': self.session_path if self.session_id is not None else None,
                'mcu': self.session_mcu if self.session_id is not None else '',
                'queue': {'pending': len(self.queue) + (1 if self.current is not None else 0),
                          'stream_points': len(self.stream),
                          'capacity': self.queue_capacity,
                          'executing': self.current.sequence_id if self.current is not None else None,
                          'remaining_points': (len(self.current.points) - self.index if self.current is not None
                                               else 0) + sum(len(c.points) for c in self.queue)},
                'pose': {'eef_pos': np.round(obs['eef_pos'], 5).tolist(),
                         'eef_axis_angle': np.round(C.matrix_to_axis_angle(obs['eef_mat']), 5).tolist(),
                         'eef_base_frame': np.round(obs['eef_pos'] - self.base_pos, 4).tolist(),
                         'gripper_qpos': np.round(obs.get('gripper_qpos', [0, 0]), 5).tolist(),
                         # 7 khớp Franka (rad), theo thứ tự robot0_joint1..7 — để Web Console vẽ tay 3D
                         'joint_pos': np.round(np.asarray(obs.get('joint_pos', [0] * 7), dtype=float), 5).tolist()},
                'limits': self.limits, 'heartbeat_timeout_s': self.heartbeat_timeout_s,
                'operator': {'watch': self.operator_watch, 'timeout_s': self.operator_timeout_s,
                             'last_heartbeat_age_s': (round(self.clock() - self.operator_last, 2)
                                                      if self.operator_watch else None)},
                'metrics': self.metrics,
                'stm32': self.stm32_panel(),
                'mcu_execution_verified': False,
            }

    def observation_record(self) -> dict:
        """Ảnh + trạng thái của CÙNG một bước vật lý (ảnh chưa mã hoá)."""
        with self.lock:
            o = self.obs
            return {
                'contract': C.CONTRACT, 'run_id': self.run_id, 'obs_id': self._obs_id,
                'step': self.step_count, 'sim_time': round(self.sim_time, 3),
                'captured_unix': round(self.obs_wall, 4), 'status': self.status,
                'hold_latched': self.hold_latched,
                'task': {'suite': self.task['suite'], 'task_id': self.task['task_id'],
                         'description': self.task['description']},
                'robot_state': {
                    'eef_pos': o['eef_pos'].tolist(), 'eef_mat': np.asarray(o['eef_mat']).reshape(3, 3).tolist(),
                    'eef_quat': np.asarray(o.get('eef_quat', [0, 0, 0, 1])).tolist(),
                    'gripper_qpos': np.asarray(o.get('gripper_qpos', [0, 0])).tolist(),
                    'gripper_qvel': np.asarray(o.get('gripper_qvel', [0, 0])).tolist(),
                    'joint_pos': np.asarray(o.get('joint_pos', [0] * 7)).tolist(),
                    'joint_vel': np.asarray(o.get('joint_vel', [0] * 7)).tolist(),
                    'base_pos': self.base_pos.tolist()},
                '_images': o['images'],
            }

    def close(self):
        with self.lock:
            if self._log:
                self._log.close()
                self._log = None
            self.backend.close()


def _jsonable(x):
    if isinstance(x, np.ndarray):
        return np.round(x, 6).tolist()
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    return str(x)
