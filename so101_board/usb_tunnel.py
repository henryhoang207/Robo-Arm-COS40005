#!/usr/bin/env python3
"""Pure USB-C HTTP & raw-TCP tunnel from WSL2 `127.0.0.1:<port>` to VENTUNO Q `127.0.0.1:<port>`.

Why this exists: under WSL2 NAT networking, Windows `adb.exe forward tcp:<port> tcp:<port>` binds
Windows `127.0.0.1:<port>`, which is not shared with WSL2's `127.0.0.1`. This script sets up
native USB-C `adb.exe forward` for every requested port, then relays:
  - HTTP ports (e.g. SmolVLA :8767, X-VLA status :8080) through a pool of persistent Windows
    `python.exe` stdio workers (~3 ms latency, concurrent health checks during slow inference).
  - Raw binary TCP ports (e.g. X-VLA RPC :8766) through per-connection binary Windows `python.exe`
    socket pumps (bit-exact `O_BINARY` framing, zero Wi-Fi/LAN, zero Windows Firewall rules).

Run in WSL:
    python3 so101_board/usb_tunnel.py --port 8767          # SO-101 SmolVLA only
    python3 so101_board/usb_tunnel.py --all                # SmolVLA :8767 + X-VLA :8766 & :8080
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ADB_GLOB = "/mnt/c/Users/*/AppData/Local/AppLab/*/data/packages/arduino/tools/adb/*/adb.exe"
WIN_PYTHON_CANDIDATES = (
    "/mnt/c/Windows/py.exe",
    "/mnt/c/Users/*/AppData/Local/Programs/Python/Python*/python.exe",
)

# Runs on Windows via `python.exe`: relays 1-line JSON HTTP calls to Windows 127.0.0.1:<port>.
WIN_WORKER_CODE = r"""
import base64, json, sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

port = int(sys.argv[1])
opener = build_opener(ProxyHandler({}))
out = sys.stdout
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req_obj = json.loads(raw)
    url = f"http://127.0.0.1:{port}{req_obj['path']}"
    body = base64.b64decode(req_obj["body_b64"]) if req_obj.get("body_b64") else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    timeout = float(req_obj.get("timeout", 60.0))
    req = Request(url, data=body, headers=headers, method=req_obj["method"])
    try:
        with opener.open(req, timeout=timeout) as resp:
            reply = {"status": resp.status, "body_b64": base64.b64encode(resp.read()).decode("ascii")}
    except HTTPError as exc:
        reply = {"status": exc.code, "body_b64": base64.b64encode(exc.read()).decode("ascii")}
    except Exception as exc:
        err = json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}).encode("utf-8")
        reply = {"status": 502, "body_b64": base64.b64encode(err).decode("ascii")}
    out.write(json.dumps(reply) + "\n")
    out.flush()
""".strip()

# Runs on Windows via `python.exe`: raw bidirectional binary pipe stdin/stdout <-> 127.0.0.1:<port>.
WIN_TCP_BRIDGE_CODE = r"""
import os, socket, sys, threading

if sys.platform == "win32":
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

port = int(sys.argv[1])
try:
    sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
except OSError:
    sys.exit(2)
sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
sock.settimeout(None)
stdin_fd = sys.stdin.fileno()
stdout_fd = sys.stdout.fileno()

def in_to_sock():
    try:
        while True:
            chunk = os.read(stdin_fd, 65536)
            if not chunk:
                break
            sock.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

t = threading.Thread(target=in_to_sock, daemon=True)
t.start()
try:
    while True:
        data = sock.recv(65536)
        if not data:
            break
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            sent += os.write(stdout_fd, view[sent:])
except OSError:
    pass
finally:
    try:
        sock.close()
    except OSError:
        pass
""".strip()


def find_adb(explicit: str | None = None) -> str:
    for cand in (explicit, os.getenv("SO101_ADB")):
        if cand:
            return cand
    found = sorted(glob.glob(ADB_GLOB)) or [p for p in (shutil.which("adb"), shutil.which("adb.exe")) if p]
    if not found:
        raise SystemExit("ERROR: adb.exe not found; pass --adb or set SO101_ADB")
    return found[-1]


def find_win_python(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    hit = shutil.which("python.exe")
    if hit:
        return hit
    for pat in WIN_PYTHON_CANDIDATES:
        matches = sorted(glob.glob(pat))
        if matches:
            return matches[-1]
    raise SystemExit("ERROR: Windows python.exe not found; pass --win-python")


class _WinWorker:
    """One persistent Windows stdio worker -> Windows 127.0.0.1:<port> (adb forward)."""

    def __init__(self, win_python: str, port: int) -> None:
        self._win_python = win_python
        self._port = port
        self._proc: subprocess.Popen[str] | None = None
        self._start()

    def _start(self) -> None:
        self._proc = subprocess.Popen(
            [self._win_python, "-u", "-c", WIN_WORKER_CODE, str(self._port)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def call(self, line_out: str) -> tuple[int, bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        try:
            self._proc.stdin.write(line_out)
            self._proc.stdin.flush()
            raw = self._proc.stdout.readline()
        except OSError as exc:
            self.close()
            err = json.dumps({"ok": False, "error": f"Windows relay IO error: {exc}"}).encode("utf-8")
            return 502, err
        if not raw:
            self.close()
            return 502, b'{"ok":false,"error":"Windows relay exited"}'
        reply = json.loads(raw)
        return int(reply["status"]), base64.b64decode(reply["body_b64"])

    def close(self) -> None:
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None


class WinRelay:
    """Pool of persistent Windows stdio workers so GET /api/status never blocks behind POST /api/infer."""

    def __init__(self, win_python: str, port: int, max_workers: int = 4) -> None:
        self._win_python = win_python
        self._port = port
        self._sem = threading.Semaphore(max_workers)
        self._pool_lock = threading.Lock()
        self._idle: list[_WinWorker] = []
        self._all: list[_WinWorker] = []
        self._closed = False
        first = _WinWorker(win_python, port)
        self._idle.append(first)
        self._all.append(first)

    def _acquire(self) -> _WinWorker | None:
        self._sem.acquire()
        with self._pool_lock:
            if self._closed:
                self._sem.release()
                return None
            if self._idle:
                return self._idle.pop()
            worker = _WinWorker(self._win_python, self._port)
            self._all.append(worker)
            return worker

    def _release(self, worker: _WinWorker) -> None:
        close_now = False
        with self._pool_lock:
            if self._closed:
                close_now = True
            else:
                self._idle.append(worker)
        if close_now:
            worker.close()
        self._sem.release()

    def forward(self, method: str, path: str, body: bytes | None, timeout: float = 60.0) -> tuple[int, bytes]:
        payload = {
            "method": method,
            "path": path,
            "body_b64": base64.b64encode(body).decode("ascii") if body else None,
            "timeout": timeout,
        }
        line_out = json.dumps(payload) + "\n"
        worker = self._acquire()
        if worker is None:
            return 503, b'{"ok":false,"error":"Tunnel shutting down"}'
        try:
            return worker.call(line_out)
        finally:
            self._release(worker)

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            workers = list(self._all)
            self._idle.clear()
            self._all.clear()
        for worker in workers:
            worker.close()


class ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_http_handler(relay: WinRelay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            if not self.path.startswith("/api/status"):
                super().log_message(fmt, *args)

        def _handle(self, method: str) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(size) if size > 0 else None
            timeout = 5.0 if method == "GET" else 60.0
            status, resp_bytes = relay.forward(method, self.path, body, timeout=timeout)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp_bytes)))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(resp_bytes)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return Handler


def make_tcp_handler(win_python: str, target_port: int):
    """Per-connection raw binary TCP relay through Windows `python.exe` -> 127.0.0.1:<target_port>."""

    class TcpHandler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            sock: socket.socket = self.request
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            proc = subprocess.Popen(
                [win_python, "-u", "-c", WIN_TCP_BRIDGE_CODE, str(target_port)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=sys.stderr,
                bufsize=0,
            )
            assert proc.stdin is not None and proc.stdout is not None
            stdin_fd = proc.stdin.fileno()
            stdout_fd = proc.stdout.fileno()

            def sock_to_proc() -> None:
                try:
                    while True:
                        data = sock.recv(65536)
                        if not data:
                            break
                        view = memoryview(data)
                        sent = 0
                        while sent < len(view):
                            sent += os.write(stdin_fd, view[sent:])
                except OSError:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

            t = threading.Thread(target=sock_to_proc, daemon=True)
            t.start()
            try:
                while True:
                    chunk = os.read(stdout_fd, 65536)
                    if not chunk:
                        break
                    sock.sendall(chunk)
            except OSError:
                pass
            finally:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()

    return TcpHandler


def _parse_ports(raw: str | None) -> list[int]:
    if not raw:
        return []
    return [int(p.strip()) for p in raw.split(",") if p.strip()]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="WSL2 -> VENTUNO Q USB-C ADB HTTP & TCP tunnel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767, help="Single HTTP port (default: 8767)")
    parser.add_argument("--remote-port", type=int, default=None, help="Board port for --port (defaults to --port)")
    parser.add_argument("--http-ports", default=None, help="Comma-separated HTTP ports to forward (e.g. 8767,8080)")
    parser.add_argument("--tcp-ports", default=None, help="Comma-separated raw TCP ports to forward (e.g. 8766)")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Forward all demo ports over USB-C: HTTP 8767 (SmolVLA) + HTTP 8080 & TCP 8766 (X-VLA)",
    )
    parser.add_argument("--serial", default=None, help="Specific ADB USB serial (default: -d)")
    parser.add_argument("--adb", default=None, help="Path to adb.exe")
    parser.add_argument("--win-python", default=None, help="Path to Windows python.exe")
    args = parser.parse_args(argv)

    adb = find_adb(args.adb)
    win_py = find_win_python(args.win_python)
    adb_prefix = [adb, *(["-s", args.serial] if args.serial else ["-d"])]

    if args.all:
        http_ports = [(8767, 8767), (8080, 8080)]
        tcp_ports = [(8766, 8766)]
    elif args.http_ports or args.tcp_ports:
        http_ports = [(p, p) for p in _parse_ports(args.http_ports)]
        tcp_ports = [(p, p) for p in _parse_ports(args.tcp_ports)]
    else:
        http_ports = [(args.port, args.remote_port or args.port)]
        tcp_ports = []

    servers: list[Any] = []
    relays: list[WinRelay] = []
    threads: list[threading.Thread] = []

    for local_p, remote_p in http_ports:
        subprocess.run([*adb_prefix, "forward", f"tcp:{local_p}", f"tcp:{remote_p}"], check=True)
        relay = WinRelay(win_py, local_p)
        srv = ReusableHTTPServer((args.host, local_p), make_http_handler(relay))
        relays.append(relay)
        servers.append(srv)
        print(
            f"USB-C HTTP tunnel ready: http://{args.host}:{local_p} -> adb forward -> VENTUNO Q :{remote_p}",
            flush=True,
        )

    for local_p, remote_p in tcp_ports:
        subprocess.run([*adb_prefix, "forward", f"tcp:{local_p}", f"tcp:{remote_p}"], check=True)
        srv = ReusableTCPServer((args.host, local_p), make_tcp_handler(win_py, local_p))
        servers.append(srv)
        print(
            f"USB-C TCP  tunnel ready: tcp://{args.host}:{local_p} -> adb forward -> VENTUNO Q :{remote_p}",
            flush=True,
        )

    stop_event = threading.Event()

    def stop(*_a: Any) -> None:
        stop_event.set()
        for srv in servers:
            threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)

    for srv in servers:
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        threads.append(th)

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()
        for relay in relays:
            relay.close()


if __name__ == "__main__":
    main()
