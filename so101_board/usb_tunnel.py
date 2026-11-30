#!/usr/bin/env python3
"""Pure USB-C HTTP tunnel from WSL2 `127.0.0.1:<port>` to VENTUNO Q `127.0.0.1:<port>`.

Why this exists: under WSL2 NAT networking, Windows `adb.exe forward tcp:8767 tcp:8767` binds
Windows `127.0.0.1:8767`, which is not shared with WSL2's `127.0.0.1`. This script sets up
native USB-C `adb.exe forward` once, then keeps a pool of persistent Windows `python.exe` stdio
workers open to relay HTTP requests between WSL `127.0.0.1:<port>` and Windows `127.0.0.1:<port>`
with ~3 ms latency, concurrent health checks during slow inference, zero Wi-Fi/LAN, and zero Windows Firewall rules.

Run in WSL:
    python3 so101_board/usb_tunnel.py --port 8767
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import shutil
import signal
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

# Runs once on Windows via `python.exe`: relays 1-line JSON HTTP calls to Windows 127.0.0.1:<port>.
WIN_WORKER_CODE = r"""
import base64, json, sys
from urllib.error import HTTPError, URLError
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
        # Warm one worker immediately so the first request pays zero spawn latency.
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


def make_handler(relay: WinRelay):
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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="WSL2 -> VENTUNO Q USB-C ADB HTTP tunnel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767, help="Local WSL & Windows forwarded port")
    parser.add_argument("--remote-port", type=int, default=None, help="Board port (defaults to --port)")
    parser.add_argument("--serial", default=None, help="Specific ADB USB serial (default: -d)")
    parser.add_argument("--adb", default=None, help="Path to adb.exe")
    parser.add_argument("--win-python", default=None, help="Path to Windows python.exe")
    args = parser.parse_args(argv)

    adb = find_adb(args.adb)
    win_py = find_win_python(args.win_python)
    remote = args.remote_port or args.port
    adb_cmd = [adb, *(["-s", args.serial] if args.serial else ["-d"]), "forward", f"tcp:{args.port}", f"tcp:{remote}"]
    subprocess.run(adb_cmd, check=True)

    relay = WinRelay(win_py, args.port)
    srv = ReusableHTTPServer((args.host, args.port), make_handler(relay))

    def stop(*_a: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)

    print(
        f"USB-C tunnel ready: http://{args.host}:{args.port} -> adb forward -> VENTUNO Q :{remote}",
        flush=True,
    )
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        relay.close()


if __name__ == "__main__":
    main()
