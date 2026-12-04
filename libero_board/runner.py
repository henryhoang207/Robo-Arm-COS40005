#!/usr/bin/env python3
"""Runner phía "board" cho contract franka_ee_v1.

Hôm nay runner này chạy trên LAPTOP để đóng vai VENTUNO Q khi chưa có thông tin model trên board.
Phần BoardLink chỉ dùng thư viện chuẩn + NumPy để mang nguyên lên IQ8 sau này; chỉ cần thay "policy".

Policy:
  hold    giữ nguyên tư thế (kiểm tra đường ống, robot không di chuyển)
  wiggle  vẽ vòng tròn 3 cm quanh tư thế ban đầu, mở/đóng kẹp (thấy rõ chuyển động, không cần model)
  xvla    lerobot/xvla-libero FP32 trên GPU laptop (đứng thay model trên board cho tới khi có runner IQ8)

Ví dụ (server đang chạy ở terminal khác):
  python runner.py --policy wiggle --cycles 4
  python runner.py --policy xvla --suite libero_object --task-id 0 --cycles 30
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.request

import numpy as np

import contract as C

ROOT = Path(__file__).resolve().parent


class LinkError(RuntimeError):
    pass


class BoardLink:
    """Kết nối tới server simulation: TCP điều khiển + HTTP quan sát + heartbeat nền."""

    def __init__(self, host='127.0.0.1', tcp_port=5050, http_port=8000, token='', client='runner',
                 ping_interval=0.3, path='direct', mcu='', control_unix=None, http_unix=None):
        """control_unix / http_unix: dùng Unix socket thay TCP (container App Lab đi qua relay trên host IQ8)."""
        self.http = f'http://{host}:{http_port}'
        self.http_unix = str(http_unix) if http_unix else None
        if control_unix:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(5)
            self.sock.connect(str(control_unix))
        else:
            self.sock = socket.create_connection((host, tcp_port), timeout=5)
        self.sock.settimeout(10)
        self.reader = self.sock.makefile('rb')
        self.lock = threading.Lock()
        hello = {'type': 'HELLO', 'contract': C.CONTRACT, 'token': token, 'client': client, 'path': path}
        if mcu:
            hello['mcu'] = mcu
        self.welcome = self._exchange(hello)
        if self.welcome.get('type') != 'WELCOME':
            raise LinkError(f'HELLO refused: {self.welcome}')
        self.session_id = self.welcome['session_id']
        self.run_id = self.welcome['run_id']
        self.sequence = self.welcome['accepted_sequence']
        self._stop = threading.Event()
        self.last_pong = {}
        self.link_error: Exception | None = None
        self._pinger = threading.Thread(target=self._ping_loop, args=(ping_interval,), daemon=True)
        self._pinger.start()

    def _exchange(self, obj: dict, timeout: float = 10.0) -> dict:
        with self.lock:
            self.sock.settimeout(timeout)
            self.sock.sendall((json.dumps(obj, separators=(',', ':')) + '\n').encode('utf8'))
            line = self.reader.readline(C.MAX_LINE + 1)
        if not line:
            raise LinkError('Connection closed by simulator')
        return json.loads(line)

    def _ping_loop(self, interval):
        while not self._stop.wait(interval):
            try:
                self.last_pong = self._exchange({'type': 'PING'})
            except Exception as exc:  # noqa: BLE001
                self.link_error = exc
                return

    def ctx(self, kind: str, **extra) -> dict:
        return {'type': kind, 'contract': C.CONTRACT, 'run_id': self.run_id, 'session_id': self.session_id, **extra}

    def state(self) -> dict:
        return self._exchange({'type': 'GET_STATE'})

    def reset(self, suite, task_id, init_state=0, seed=1000) -> dict:
        reply = self._exchange({'type': 'RESET', 'contract': C.CONTRACT, 'session_id': self.session_id,
                                'suite': suite, 'task_id': task_id, 'init_state': init_state, 'seed': seed},
                               timeout=90)   # dựng lại scene LIBERO mất 3–15 s
        if reply.get('type') != 'RESET_OK':
            raise LinkError(f'RESET refused: {reply}')
        self.run_id = reply['run_id']
        self.sequence = -1
        return reply

    def send_chunk(self, points: np.ndarray, obs_id: int, label='') -> dict:
        self.sequence += 1
        return self._exchange(self.ctx('ACTION_CHUNK', sequence_id=self.sequence, obs_id=int(obs_id),
                                       points=np.round(np.asarray(points, dtype=np.float64), 6).tolist(),
                                       label=label))

    def command(self, kind: str) -> dict:
        return self._exchange(self.ctx(kind))

    def observation(self, encoding='png') -> dict:
        if self.http_unix:
            import http.client

            class UnixHTTP(http.client.HTTPConnection):
                def __init__(self, path):
                    super().__init__('localhost', timeout=10)
                    self.unix_path = path

                def connect(self):
                    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    self.sock.settimeout(10)
                    self.sock.connect(self.unix_path)

            conn = UnixHTTP(self.http_unix)
            try:
                conn.request('GET', f'/api/observation?encoding={encoding}')
                resp = conn.getresponse()
                if resp.status != 200:
                    raise LinkError(f'observation HTTP {resp.status}')
                obs = json.loads(resp.read())
            finally:
                conn.close()
        else:
            with urllib.request.urlopen(f'{self.http}/api/observation?encoding={encoding}', timeout=10) as resp:
                obs = json.load(resp)
        obs['images'] = {cam: decode_image(b64) for cam, b64 in obs['images'].items()}
        return obs

    def wait_done(self, sequence_id: int, timeout_s: float = 120) -> dict:
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            if self.link_error:
                raise LinkError(f'heartbeat failed: {self.link_error}')
            s = self.state()
            if s['completed_sequence'] >= sequence_id or s['status'] not in ('READY', 'RUNNING') or s['hold_latched']:
                return s
            time.sleep(0.05)
        raise LinkError(f'chunk {sequence_id} not completed within {timeout_s} s')

    def close(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass


def decode_image(b64: str) -> np.ndarray:
    data = base64.b64decode(b64)
    try:
        import cv2
        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        return np.ascontiguousarray(bgr[..., ::-1])
    except ImportError:
        from PIL import Image
        return np.asarray(Image.open(io.BytesIO(data)).convert('RGB'))


# ---------- policy ----------

def current_pose(obs) -> tuple[np.ndarray, np.ndarray]:
    rs = obs['robot_state']
    return np.asarray(rs['eef_pos']), C.matrix_to_axis_angle(rs['eef_mat'])


class HoldPolicy:
    name = 'hold'

    def __init__(self, n=30):
        self.n = n

    def __call__(self, obs):
        pos, rot = current_pose(obs)
        return np.tile(np.concatenate([pos, rot, [-1.0]]), (self.n, 1))


class WigglePolicy:
    """Vòng tròn bán kính 3 cm trong mặt phẳng y-z quanh tư thế đầu tiên; kẹp đóng nửa sau mỗi vòng."""
    name = 'wiggle'

    def __init__(self, n=30, radius=0.03, period_steps=60):
        self.n, self.radius, self.period = n, radius, period_steps
        self.center = self.rot = None
        self.k = 0

    def __call__(self, obs):
        pos, rot = current_pose(obs)
        if self.center is None:
            self.center, self.rot = pos.copy(), rot.copy()
        pts = []
        for _ in range(self.n):
            self.k += 1
            a = 2 * math.pi * self.k / self.period
            ramp = min(1.0, self.k / 20)            # vào vòng tròn từ từ để điểm đầu không nhảy
            p = self.center + ramp * self.radius * np.array([0.0, math.sin(a), 1 - math.cos(a)])
            grip = 1.0 if (self.k // (self.period // 2)) % 2 else -1.0
            pts.append(np.concatenate([p, self.rot, [grip]]))
        return np.asarray(pts)


class XVLAPolicy:
    """lerobot/xvla-libero (FP32) — cùng chuỗi xử lý với lerobot-eval, đọc ảnh/trạng thái từ server."""
    name = 'xvla'

    def __init__(self, model='lerobot/xvla-libero', device='cuda'):
        import torch
        from lerobot.policies.factory import make_pre_post_processors
        from lerobot.policies.xvla.modeling_xvla import XVLAPolicy as Policy
        from lerobot.policies.xvla.processor_xvla import make_xvla_libero_pre_post_processors
        from lerobot.envs.utils import preprocess_observation
        from lerobot.utils.constants import ACTION
        self.torch, self.ACTION, self.prep = torch, ACTION, preprocess_observation
        t = time.monotonic()
        self.policy = Policy.from_pretrained(model)
        self.policy.config.device = device
        self.policy.to(device).eval()
        self.pre, self.post = make_pre_post_processors(
            policy_cfg=self.policy.config, pretrained_path=model,
            preprocessor_overrides={'device_processor': {'device': device}})
        self.env_pre, self.env_post = make_xvla_libero_pre_post_processors()
        self.load_s = time.monotonic() - t

    def __call__(self, obs):
        rs = obs['robot_state']
        f = lambda v: np.asarray(v, dtype=np.float64)[None]
        raw = {'pixels': {'image': obs['images']['agentview'][None], 'image2': obs['images']['wrist'][None]},
               'robot_state': {'eef': {'pos': f(rs['eef_pos']), 'quat': f(rs['eef_quat']),
                                       'mat': f(rs['eef_mat'])},
                               'gripper': {'qpos': f(rs['gripper_qpos']), 'qvel': f(rs['gripper_qvel'])},
                               'joints': {'pos': f(rs['joint_pos']), 'vel': f(rs['joint_vel'])}}}
        batch = self.prep(raw)
        batch['task'] = [obs['task']['description']]
        batch = self.env_pre(batch)
        batch = self.pre(batch)
        self.policy.reset()
        with self.torch.inference_mode():
            chunk = self.policy.predict_action_chunk(batch)          # (1, 30, 20)
        chunk = chunk.reshape(-1, chunk.shape[-1])
        chunk = self.post(chunk)
        chunk = self.env_post({self.ACTION: chunk})[self.ACTION]      # (30, 7) [pos, axis-angle, gripper ±1]
        return chunk.float().cpu().numpy().astype(np.float64)


# ---------- vòng chạy ----------

def main(argv=None):
    p = argparse.ArgumentParser(description='franka_ee_v1 runner (board stand-in)')
    p.add_argument('--policy', choices=('hold', 'wiggle', 'xvla'), default='wiggle')
    p.add_argument('--suite', default=None, help='RESET sang bộ bài này trước khi chạy (mặc định: giữ scene hiện tại)')
    p.add_argument('--task-id', type=int, default=0)
    p.add_argument('--init-state', type=int, default=0)
    p.add_argument('--seed', type=int, default=1000)
    p.add_argument('--no-reset', action='store_true', help='Không RESET; chạy tiếp trên lượt hiện tại')
    p.add_argument('--cycles', type=int, default=40, help='Số chunk tối đa')
    p.add_argument('--execute', type=int, default=30, help='Số điểm đầu của mỗi chunk được gửi đi (1..30)')
    p.add_argument('--model', default='lerobot/xvla-libero')
    p.add_argument('--device', default='cuda')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--tcp-port', type=int, default=5050)
    p.add_argument('--http-port', type=int, default=8000)
    p.add_argument('--token-file', type=Path, default=ROOT / 'runtime' / '.board-token')
    p.add_argument('--encoding', choices=('png', 'jpeg'), default='png',
                   help='png = ảnh không mất mát (đúng như env); jpeg nhỏ hơn')
    p.add_argument('--path', choices=('direct', 'mcu'), default='direct',
                   help='direct: gửi chunk thẳng tới sim. mcu: qua STM32 (hôm nay là MCU giả = lõi firmware trên laptop)')
    p.add_argument('--rpc-latency-ms', type=float, default=0.0, help='MCU giả: trễ thêm mỗi lần gọi RPC')
    p.add_argument('--wait', action='store_true',
                   help='Chế độ chờ lệnh: không tự RESET; chờ Backend /api/operator/reset + /start, chạy xong lại chờ')
    args = p.parse_args(argv)

    policy = {'hold': HoldPolicy, 'wiggle': WigglePolicy}.get(args.policy)
    policy = policy() if policy else XVLAPolicy(args.model, args.device)
    if args.policy == 'xvla':
        print(f'[runner] model loaded in {policy.load_s:.1f}s', flush=True)
    token = args.token_file.read_text(encoding='utf8').strip()
    mcu = gateway = None
    if args.path == 'mcu':
        from mcu_link import FakeMcu
        mcu = FakeMcu(rpc_latency_s=args.rpc_latency_ms / 1000)
    link = BoardLink(args.host, args.tcp_port, args.http_port, token, client=f'runner-{args.policy}',
                     path=args.path, mcu='emulated' if mcu else '')
    if mcu is not None:
        from mcu_link import McuGateway
        gateway = McuGateway(link, mcu.call)
        print(f'[runner] MCU path (emulated firmware): {gateway.probe()}', flush=True)
    log = {'policy': args.policy, 'path': args.path, 'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'cycles': []}
    if args.wait:
        def save(ep):
            out = ROOT / 'runtime' / 'runner-runs'
            out.mkdir(parents=True, exist_ok=True)
            p = out / f'{time.strftime("%Y%m%d-%H%M%S")}-{args.policy}-wait.json'
            p.write_text(json.dumps(ep, indent=1), encoding='utf8')
            print(f'[runner] EPISODE_DONE {json.dumps(ep.get("final", {}))} log {p}', flush=True)
        make = (lambda: policy) if args.policy == 'xvla' else (
            lambda: {'hold': HoldPolicy, 'wiggle': WigglePolicy}[args.policy]())
        try:
            serve(link, make, args, gateway, on_episode=save)
        except KeyboardInterrupt:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f'[runner] ERROR {type(exc).__name__}: {exc}', flush=True)
            return 1
        finally:
            if gateway is not None:
                gateway.stop_pump()
                gateway.abort()
            if mcu is not None:
                mcu.close()
            link.close()
        return 0
    try:
        return _run(args, link, policy, log, gateway)
    except Exception as exc:
        log['error'] = f'{type(exc).__name__}: {exc}'
        print(f'[runner] ERROR {log["error"]}', flush=True)
        return 1
    finally:
        if gateway is not None:
            gateway.stop_pump()
            gateway.abort()            # kết thúc lượt: MCU về HOLD, không phát thêm điểm nào
            log['mcu'] = {'forwarded_setpoints': gateway.forwarded, 'error': gateway.error,
                          'episode_ended_mid_chunk': gateway.episode_ended,
                          'final_state': gateway.mcu_state, 'hold_reason': gateway.mcu_hold_reason,
                          'forward': gateway.forward_stats()}
        if mcu is not None:
            mcu.close()
        link.close()
        out = ROOT / 'runtime' / 'runner-runs'
        out.mkdir(parents=True, exist_ok=True)
        path = out / f'{time.strftime("%Y%m%d-%H%M%S")}-{args.policy}.json'
        path.write_text(json.dumps(log, indent=1), encoding='utf8')
        print(f'[runner] log {path}', flush=True)


def serve(link, make_policy, args, gateway=None, on_episode=None, stop=None, poll_s=0.2):
    """Chế độ chờ lệnh: giữ kết nối, chờ Backend bấm Start (state.armed) rồi chạy một lượt; lặp mãi.

    Backend chọn task bằng POST /api/operator/reset, bấm Start bằng /api/operator/start, dừng bằng /stop.
    Runner không tự RESET. Mỗi lượt (run_id) chỉ chạy một lần; Stop giữa chừng -> sim HOLD -> runner quay về chờ.
    """
    import copy
    done_runs: set[str] = set()
    waiting_logged = False
    while stop is None or not stop.is_set():
        if link.link_error:
            raise LinkError(f'heartbeat failed: {link.link_error}')
        s = link.state()
        ready = (s['status'] == 'READY' and s.get('armed') and not s['hold_latched']
                 and s['run_id'] not in done_runs)
        if not ready:
            if not waiting_logged:
                print(f'[runner] WAITING for operator start (status {s["status"]}, run {s["run_id"]})', flush=True)
                waiting_logged = True
            time.sleep(poll_s)
            continue
        waiting_logged = False
        link.run_id = s['run_id']
        link.sequence = s['accepted_sequence']
        a = copy.copy(args)
        a.no_reset = True
        log = {'policy': getattr(args, 'policy', '?'), 'path': getattr(args, 'path', 'direct'),
               'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'cycles': [], 'task': s['task'], 'mode': 'wait'}
        print(f'[runner] START run {s["run_id"]} {s["task"]["suite"]}:{s["task"]["task_id"]} '
              f'"{s["task"]["description"]}"', flush=True)
        try:
            _run(a, link, make_policy(), log, gateway)
        except LinkError:
            raise
        except Exception as exc:  # noqa: BLE001 — một lượt lỗi không làm chết runner
            log['error'] = f'{type(exc).__name__}: {exc}'
            print(f'[runner] EPISODE ERROR {log["error"]}', flush=True)
        finally:
            done_runs.add(s['run_id'])
            if gateway is not None:
                gateway.stop_pump()
                gateway.abort()
        if on_episode is not None:
            on_episode(log)


def _wait_done(link, seq, gateway, timeout_s=120):
    if gateway is None:
        return link.wait_done(seq, timeout_s)
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if gateway.error:
            s = link.state()
            s['gateway_error'] = gateway.error
            return s
        s = link.state()
        if s['completed_sequence'] >= seq or s['status'] not in ('READY', 'RUNNING') or s['hold_latched']:
            return s
        time.sleep(0.05)
    raise LinkError(f'chunk {seq} not completed within {timeout_s} s')


def _run(args, link, policy, log, gateway=None):
    if True:
        if not args.no_reset:
            t = time.monotonic()
            r = link.reset(args.suite or link.welcome['task']['suite'], args.task_id, args.init_state, args.seed)
            print(f'[runner] RESET {r["task"]["suite"]}:{r["task"]["task_id"]} "{r["task"]["description"]}" '
                  f'({time.monotonic() - t:.1f}s) run {r["run_id"]}', flush=True)
        log['run_id'] = link.run_id
        if gateway is not None:
            from mcu_link import pose6
            first = link.observation('jpeg')
            gateway.open(first['robot_state']['base_pos'], pose6(first['robot_state']))
        final = None
        for cycle in range(args.cycles):
            t0 = time.monotonic()
            obs = link.observation(args.encoding)
            t1 = time.monotonic()
            points = policy(obs)[:args.execute]
            t2 = time.monotonic()
            if gateway is None:
                reply = link.send_chunk(points, obs['obs_id'], label=f'{args.policy}#{cycle}')
            else:
                gateway.feedback(pose6(obs['robot_state']))
                link.sequence += 1
                code, info = gateway.submit(points, link.sequence, obs['obs_id'])
                reply = {'type': 'ACK', **info} if code == 'OK' else {
                    'type': 'REJECTED', 'code': code, 'reason': f'rejected by MCU ({info})'}
            t3 = time.monotonic()
            if reply.get('type') != 'ACK':
                print(f'[runner] chunk {link.sequence} REJECTED {reply.get("code")}: {reply.get("reason")}', flush=True)
                log['cycles'].append({'cycle': cycle, 'rejected': reply.get('code'), 'reason': reply.get('reason')})
                final = reply
                break
            state = _wait_done(link, link.sequence, gateway)
            t4 = time.monotonic()
            if state.get('gateway_error'):
                print(f'[runner] gateway stopped: {state["gateway_error"]}', flush=True)
                log['cycles'].append({'cycle': cycle, 'gateway_error': state['gateway_error']})
                final = state
                break
            rec = {'cycle': cycle, 'sequence_id': link.sequence, 'obs_id': obs['obs_id'], 'points': len(points),
                   'obs_ms': round((t1 - t0) * 1000), 'infer_ms': round((t2 - t1) * 1000),
                   'send_ms': round((t3 - t2) * 1000), 'exec_ms': round((t4 - t3) * 1000),
                   'status': state['status'], 'step': state['step'],
                   'gripper_cmd_last': float(points[-1, 6])}
            if gateway is not None:
                rec['mcu_rpc_calls'] = reply.get('rpc_calls')
                rec['mcu_submit_ms'] = reply.get('submit_ms')
            log['cycles'].append(rec)
            print(f'[runner] cycle {cycle:2d} seq {link.sequence:2d} | infer {rec["infer_ms"]:5d} ms | '
                  f'exec {rec["exec_ms"]:5d} ms | step {state["step"]:3d} | {state["status"]}'
                  + (f' HOLD {state["hold_reason"]}' if state['hold_latched'] else ''), flush=True)
            final = state
            if state['status'] not in ('READY', 'RUNNING') or state['hold_latched']:
                break
        log['final'] = {k: final.get(k) for k in ('status', 'end_reason', 'step', 'hold_reason', 'code')} if final else {}
        print(f'[runner] END {log["final"]}', flush=True)
    return 0 if log['final'].get('status') in ('SUCCESS', 'RUNNING', 'TIMEOUT') else 1


if __name__ == '__main__':
    sys.exit(main())
