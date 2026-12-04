#!/usr/bin/env python3
"""Server board mode cho LIBERO/Franka, contract franka_ee_v1. Chạy trên LAPTOP (WSL), chỉ nghe 127.0.0.1.

  TCP 5050  điều khiển: JSON một dòng/message (HELLO, PING, GET_STATE, RESET, ACTION_CHUNK, ABORT, RESUME)
  HTTP 8000 quan sát:  /api/observation (2 ảnh + trạng thái cùng một bước), /api/state, dashboard /

Board nối vào qua một cáp USB-C bằng `adb reverse tcp:5050 tcp:5050` và `adb reverse tcp:18000 tcp:8000`.

Ví dụ:
  python server.py                          # LIBERO thật, libero_object task 0, lockstep
  python server.py --backend fake           # không cần LIBERO, để thử giao thức
  python server.py --record --mode realtime # ghi video mỗi lượt, sim chạy liên tục 20 Hz
"""
from __future__ import annotations

import argparse
import base64
import hmac
import json
from pathlib import Path
import secrets
import signal
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import numpy as np

import contract as C
from sim_core import Simulation, SUITES

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / 'runtime'


# ---------- mã hoá ảnh ----------

def encode_image(rgb: np.ndarray, encoding: str) -> bytes:
    try:
        import cv2
        bgr = np.ascontiguousarray(rgb[..., ::-1])
        params = [cv2.IMWRITE_JPEG_QUALITY, 95] if encoding == 'jpeg' else [cv2.IMWRITE_PNG_COMPRESSION, 1]
        ok, buf = cv2.imencode('.jpg' if encoding == 'jpeg' else '.png', bgr, params)
        if not ok:
            raise RuntimeError('cv2.imencode failed')
        return buf.tobytes()
    except ImportError:
        import io
        from PIL import Image
        out = io.BytesIO()
        Image.fromarray(rgb).save(out, format='JPEG' if encoding == 'jpeg' else 'PNG', quality=95)
        return out.getvalue()


class ImageCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.data: dict = {}

    def get(self, run_id, obs_id, cam, encoding, rgb):
        with self.lock:
            if self.key != (run_id, obs_id):
                self.key, self.data = (run_id, obs_id), {}
            if (cam, encoding) not in self.data:
                self.data[(cam, encoding)] = encode_image(rgb, encoding)
            return self.data[(cam, encoding)]


# ---------- ghi video ----------

class Recorder:
    """Ghi mỗi lượt chạy một MP4 20 fps: trái = agentview (đã lật cho dễ nhìn), phải = wrist."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.run_id = None
        self.writer = None
        self.path = None

    def add(self, run_id: str, images: dict):
        import cv2
        frame = np.concatenate([images['agentview'][::-1, ::-1], images['wrist'][::-1, ::-1]], axis=1)
        frame = np.ascontiguousarray(frame[..., ::-1])
        if run_id != self.run_id:
            self.close()
            self.folder.mkdir(parents=True, exist_ok=True)
            self.path = self.folder / f'{time.strftime("%Y%m%d-%H%M%S")}-{run_id}.mp4'
            h, w = frame.shape[:2]
            self.writer = cv2.VideoWriter(str(self.path), cv2.VideoWriter_fourcc(*'mp4v'), C.CONTROL_HZ, (w, h))
            self.run_id = run_id
        self.writer.write(frame)

    def close(self):
        if self.writer is not None:
            self.writer.release()
            print(f'[server] video: {self.path}', flush=True)
        self.writer = None
        self.run_id = None


# ---------- HTTP ----------

def make_http_handler(sim: Simulation, cache: ImageCache, operator_token: str = ""):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def send_bytes(self, body, mime, status=200, headers=None):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def send_json(self, data, status=200):
            self.send_bytes(json.dumps(data, allow_nan=False).encode('utf8'), 'application/json', status)

        def do_GET(self):
            url = urlsplit(self.path)
            route = url.path
            query = parse_qs(url.query)
            if route in ('/', '/index.html'):
                self.send_bytes((ROOT / 'web' / 'index.html').read_bytes(), 'text/html; charset=utf-8')
            elif route == '/api/state':
                self.send_json(sim.snapshot())
            elif route == '/api/contract':
                self.send_json({'contract': C.CONTRACT, 'action_dim': C.ACTION_DIM, 'control_hz': C.CONTROL_HZ,
                                'max_points': C.MAX_POINTS, 'reject_codes': C.REJECT_CODES,
                                'limits': sim.limits, 'suites': SUITES})
            elif route == '/api/observation':
                encoding = query.get('encoding', ['jpeg'])[0]
                if encoding not in ('jpeg', 'png'):
                    self.send_json({'error': 'encoding must be jpeg or png'}, 400)
                    return
                rec = sim.observation_record()
                images = rec.pop('_images')
                rec['encoding'] = encoding
                rec['images'] = {cam: base64.b64encode(cache.get(rec['run_id'], rec['obs_id'], cam, encoding,
                                                                 images[cam])).decode('ascii')
                                 for cam in ('agentview', 'wrist')}
                rec['image_shape'] = list(images['agentview'].shape)
                self.send_json(rec)
            elif route in ('/api/camera/agentview', '/api/camera/wrist'):
                rec = sim.observation_record()
                cam = route.rsplit('/', 1)[1]
                body = cache.get(rec['run_id'], rec['obs_id'], cam, 'jpeg', rec['_images'][cam])
                self.send_bytes(body, 'image/jpeg', headers={'X-Obs-Id': rec['obs_id']})
            else:
                self.send_json({'error': 'Not found'}, 404)

        def do_POST(self):
            route = urlsplit(self.path).path
            prefix = '/api/operator/'
            if not route.startswith(prefix) or route[len(prefix):] not in ('reset', 'stop', 'resume', 'start', 'heartbeat'):
                self.send_json({'error': 'Motion commands go over the authenticated TCP link (port 5050). '
                                         'HTTP only accepts /api/operator/{reset,stop,resume,start,heartbeat}'}, 403)
                return
            if not operator_token or self.client_address[0] not in ('127.0.0.1', '::1') \
                    or self.headers.get('Origin'):
                self.send_json({'ok': False, 'code': 'NOT_AUTHENTICATED',
                                'reason': 'Operator API: localhost only, no browser cross-origin'}, 403)
                return
            auth = self.headers.get('Authorization', '')
            if not hmac.compare_digest(auth, f'Bearer {operator_token}'):
                self.send_json({'ok': False, 'code': 'NOT_AUTHENTICATED', 'reason': 'Bad operator token'}, 401)
                return
            try:
                size = int(self.headers.get('Content-Length') or 0)
                if not 0 <= size <= C.MAX_LINE:
                    raise ValueError('body too large')
                body = json.loads(self.rfile.read(size)) if size else {}
            except (ValueError, json.JSONDecodeError):
                self.send_json({'ok': False, 'code': 'BAD_MESSAGE', 'reason': 'Body must be a JSON object'}, 400)
                return
            reply = sim.operator(route[len(prefix):], body)
            self.send_json(reply, 200 if reply['ok'] else 409)
    return Handler


# ---------- TCP ----------

def make_tcp_handler(sim: Simulation, token: str):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            if self.client_address[0] not in ('127.0.0.1', '::1'):
                return
            self.connection.settimeout(2.5)
            session = None
            try:
                hello = self.read()
                if not isinstance(hello, dict) or hello.get('type') != 'HELLO':
                    self.write(C.ContractError('BAD_MESSAGE', 'First message must be HELLO').reply())
                    return
                if hello.get('contract') != C.CONTRACT:
                    self.write(C.ContractError('BAD_CONTRACT', f'contract must be "{C.CONTRACT}"').reply())
                    return
                if not hmac.compare_digest(str(hello.get('token', '')), token):
                    self.write(C.ContractError('NOT_AUTHENTICATED', 'Bad token').reply())
                    return
                try:
                    session = sim.open_session(f"{hello.get('client', '?')}@{self.client_address[0]}",
                                               path=hello.get('path', 'direct'), mcu=hello.get('mcu', ''))
                except C.ContractError as exc:
                    self.write(exc.reply())
                    return
                snap = sim.snapshot()
                self.write({'type': 'WELCOME', 'session_id': session, 'contract': C.CONTRACT,
                            'action_dim': C.ACTION_DIM, 'control_hz': C.CONTROL_HZ, 'max_points': C.MAX_POINTS,
                            'heartbeat_timeout_s': sim.heartbeat_timeout_s, 'limits': sim.limits,
                            'run_id': snap['run_id'], 'status': snap['status'], 'task': snap['task'],
                            'base_pos': snap['base_pos'], 'hold_latched': snap['hold_latched'],
                            'accepted_sequence': snap['accepted_sequence'], 'mode': snap['mode'],
                            'path': snap['path'], 'stream_capacity': C.STREAM_CAPACITY})
                while True:
                    obj = self.read()
                    if obj is None:
                        break
                    if not isinstance(obj, dict):
                        self.write(C.ContractError('BAD_MESSAGE', 'Expected a JSON object').reply())
                        continue
                    kind = obj.get('type')
                    if kind == 'PING':
                        sim.heartbeat(session)
                        s = sim.snapshot()
                        self.write({'type': 'PONG', **{k: s[k] for k in (
                            'run_id', 'status', 'hold_latched', 'hold_reason', 'accepted_sequence',
                            'completed_sequence', 'step', 'obs_id')}})
                    elif kind == 'GET_STATE':
                        sim.heartbeat(session)
                        self.write({'type': 'STATE', **sim.snapshot()})
                    else:
                        reply = sim.command(obj, session)
                        sim.heartbeat(session)
                        self.write(reply)
            except (OSError, ValueError, TypeError):
                pass
            finally:
                if session is not None:
                    sim.close_session(session, 'CONNECTION_LOST')

        def read(self):
            line = self.rfile.readline(C.MAX_LINE + 1)
            if not line:
                return None
            if len(line) > C.MAX_LINE or not line.endswith(b'\n'):
                raise ValueError('Invalid or oversized frame')
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return 'invalid'

        def write(self, obj):
            self.wfile.write((json.dumps(obj, separators=(',', ':'), allow_nan=False) + '\n').encode('utf8'))
            self.wfile.flush()
    return Handler


class ThreadTCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------- chạy ----------

def control_loop(sim: Simulation, stop: threading.Event, realtime_pacing: bool, recorder: Recorder | None):
    next_t = time.monotonic()
    while not stop.is_set():
        stepped = sim.tick()
        if stepped:
            if recorder is not None:
                rec = sim.observation_record()
                recorder.add(rec['run_id'], rec['_images'])
            if realtime_pacing:
                next_t += C.DT
                delay = next_t - time.monotonic()
                if delay > 0:
                    stop.wait(delay)
                else:
                    next_t = time.monotonic()
        else:
            stop.wait(0.005)
            next_t = time.monotonic()


class BoardServer:
    """Gói server để chạy trong tiến trình (CLI) hoặc trong test."""

    def __init__(self, sim: Simulation, token: str, web_port=8000, tcp_port=5050, realtime_pacing=True, operator_token: str = "",
                 recorder: Recorder | None = None):
        self.sim = sim
        self.stop = threading.Event()
        self.http = ThreadingHTTPServer(('127.0.0.1', web_port), make_http_handler(sim, ImageCache(), operator_token))
        self.http.daemon_threads = True
        self.tcp = ThreadTCP(('127.0.0.1', tcp_port), make_tcp_handler(sim, token))
        self.recorder = recorder
        self.threads = [threading.Thread(target=self.http.serve_forever, daemon=True, name='http'),
                        threading.Thread(target=self.tcp.serve_forever, daemon=True, name='tcp'),
                        threading.Thread(target=control_loop, args=(sim, self.stop, realtime_pacing, recorder),
                                         daemon=True, name='control')]

    @property
    def ports(self):
        return self.http.server_address[1], self.tcp.server_address[1]

    def start(self):
        for t in self.threads:
            t.start()
        return self

    def shutdown(self):
        self.stop.set()
        self.http.shutdown()
        self.tcp.shutdown()
        self.http.server_close()
        self.tcp.server_close()
        self.threads[2].join(timeout=5)
        if self.recorder is not None:
            self.recorder.close()
        self.sim.close()


def load_token(path: Path | None) -> tuple[str, Path]:
    path = path or RUNTIME / '.board-token'
    if path.exists():
        token = path.read_text(encoding='utf8').strip()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_hex(16)
        path.write_text(token + '\n', encoding='utf8')
    if len(token) < 16:
        raise SystemExit(f'Token in {path} must be >= 16 characters')
    return token, path


def main(argv=None):
    p = argparse.ArgumentParser(description='LIBERO/Franka board-mode simulator (franka_ee_v1)')
    p.add_argument('--backend', choices=('libero', 'fake'), default='libero')
    p.add_argument('--mode', choices=('lockstep', 'realtime'), default='lockstep',
                   help='lockstep: sim đứng yên khi không có chunk (mặc định). realtime: sim chạy liên tục 20 Hz, '
                        'giữ tư thế cuối trong lúc board suy luận')
    p.add_argument('--fast', action='store_true', help='Chạy chunk nhanh nhất có thể thay vì đúng 20 Hz thời gian thực')
    p.add_argument('--suite', choices=SUITES, default='libero_object')
    p.add_argument('--task-id', type=int, default=0)
    p.add_argument('--init-state', type=int, default=0)
    p.add_argument('--seed', type=int, default=1000)
    p.add_argument('--max-steps', type=int, default=800)
    p.add_argument('--web-port', type=int, default=8000)
    p.add_argument('--tcp-port', type=int, default=5050)
    p.add_argument('--token-file', type=Path)
    p.add_argument('--operator-token-file', type=Path, help='Token cho Backend (mặc định runtime/.operator-token)')
    p.add_argument('--record', action='store_true', help='Ghi MP4 mỗi lượt vào runtime/videos/')
    p.add_argument('--no-logs', action='store_true')
    args = p.parse_args(argv)

    if args.backend == 'libero':
        from libero_backend import LiberoBackend
        backend = LiberoBackend(max_steps=args.max_steps)
    else:
        from fake_backend import FakeBackend
        backend = FakeBackend(max_steps=args.max_steps)
    import sim_core
    sim_core.DEFAULT_TASK.update(suite=args.suite, task_id=args.task_id, init_state=args.init_state, seed=args.seed)
    token, token_path = load_token(args.token_file)
    operator_token, operator_path = load_token(args.operator_token_file or RUNTIME / '.operator-token')
    sim = Simulation(backend, mode=args.mode, max_steps=args.max_steps,
                     log_dir=None if args.no_logs else RUNTIME / 'runs')
    recorder = Recorder(RUNTIME / 'videos') if args.record else None
    server = BoardServer(sim, token, args.web_port, args.tcp_port, realtime_pacing=not args.fast,
                         operator_token=operator_token, recorder=recorder).start()
    print(f'[server] operator API (Backend) POST /api/operator/* token {operator_path}', flush=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    s = sim.snapshot()
    print(f'[server] {C.CONTRACT} | backend={args.backend} mode={args.mode} | '
          f'{s["task"]["suite"]}:{s["task"]["task_id"]} "{s["task"]["description"]}"', flush=True)
    print(f'[server] dashboard http://127.0.0.1:{args.web_port}  control tcp 127.0.0.1:{args.tcp_port}  '
          f'token {token_path}', flush=True)
    try:
        while not stop.is_set():
            stop.wait(0.5)
    finally:
        print('[server] stopping', flush=True)
        server.shutdown()


if __name__ == '__main__':
    sys.exit(main())
