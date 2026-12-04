"""Chạy trên HOST IQ8 (laptop gửi mã qua stdin của `adb shell`). Chỉ dùng thư viện chuẩn.

Container App Lab có mạng riêng nên không thấy 127.0.0.1 của host, nơi `adb reverse` kết thúc. Relay tạo Unix socket
trong thư mục app (được bind-mount vào container tại /app) và nối từng kết nối tới loopback của host:

  <app>/runtime/control.sock -> 127.0.0.1:5050   (adb reverse -> server simulation trên laptop, điều khiển)
  <app>/runtime/obs.sock     -> 127.0.0.1:18000  (adb reverse -> HTTP 8000 trên laptop, ảnh + trạng thái)

Không mở cổng TCP nào, không đọc token. Chết theo cáp USB / adb shell; laptop khởi động lại. Cùng cách đã chạy ở Sprint 1.
"""
import argparse
import os
from pathlib import Path
import select
import signal
import socket
import sys
import threading


def pump(client, port):
    with client:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=3) as up:
                client.settimeout(None)
                up.settimeout(None)
                while True:
                    readable, _, _ = select.select([client, up], [], [], 1.0)
                    for src in readable:
                        data = src.recv(65536)
                        if not data:
                            return
                        (up if src is client else client).sendall(data)
        except OSError as exc:
            print('RELAY_CONNECTION_ENDED', port, type(exc).__name__, flush=True)


def serve(path: Path, port: int):
    if path.exists() or path.is_symlink():
        path.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    os.chmod(path, 0o660)
    srv.listen(8)
    print(f'RELAY_LISTEN {path} -> 127.0.0.1:{port}', flush=True)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=pump, args=(conn, port), daemon=True).start()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--app-dir', required=True)
    p.add_argument('--control-port', type=int, default=5050)
    p.add_argument('--obs-port', type=int, default=18000)
    a = p.parse_args()
    runtime = Path(a.app_dir) / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    for name, port in (('control.sock', a.control_port), ('obs.sock', a.obs_port)):
        threading.Thread(target=serve, args=(runtime / name, port), daemon=True).start()
    print('RELAY_READY', flush=True)
    try:
        while True:
            threading.Event().wait(3600)
    finally:
        for name in ('control.sock', 'obs.sock'):
            try:
                (runtime / name).unlink()
            except OSError:
                pass


main()
