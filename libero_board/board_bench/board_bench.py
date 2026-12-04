#!/usr/bin/env python3
"""Đo VENTUNO Q cho contract franka_ee_v1 — chạy trên LAPTOP (WSL), board cắm qua USB-C.

  python board_bench/board_bench.py inventory    # kiểm kê board: model, venv, NPU, RAM, đĩa, app
  python board_bench/board_bench.py usb          # USB-C: RTT, lệch đồng hồ, tốc độ tải ảnh
  python board_bench/board_bench.py push-bench   # chép app "Libero Bench" lên board -> bấm Run trong App Lab
  python board_bench/board_bench.py pull-bench   # lấy kết quả đo Bridge/RPC + firmware về laptop
  python board_bench/board_bench.py report       # viết SUMMARY.md từ các kết quả đã có
  python board_bench/board_bench.py all          # inventory + usb + push-bench (rồi bấm Run, rồi pull-bench)

  --rehearsal : không cần board. "Board" là chính laptop (lệnh shell chạy local, Bridge là MCU giả = lõi firmware
                biên dịch cho laptop). Dùng để kiểm tra script trước ngày có board; số đo KHÔNG phải của board.

Kết quả: docs/evidence/board-bench-<thời-gian>/ (inventory.txt, usb.json, bridge.json, SUMMARY.md).
Các lệnh nối tiếp nhau dùng chung thư mục mới nhất (ghi trong runtime/board-bench-latest.txt), hoặc --out.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ADB_GLOB = '/mnt/c/Users/*/AppData/Local/AppLab/*/data/packages/arduino/tools/adb/*/adb.exe'
BOARD_APPS = '/home/arduino/ArduinoApps'
APP_DIR_NAME = 'libero-bench'
USB_PORT = 18001
LATEST = ROOT / 'runtime' / 'board-bench-latest.txt'


class BenchError(RuntimeError):
    pass


def say(text):
    print(f'[{datetime.now():%H:%M:%S}] {text}', flush=True)


# ---------- ADB (cùng cách làm với board mode Sprint 1) ----------

def find_adb(explicit=None):
    for candidate in (explicit, os.getenv('SO101_ADB')):
        if candidate:
            return candidate
    found = sorted(glob.glob(ADB_GLOB)) or [p for p in (shutil.which('adb'), shutil.which('adb.exe')) if p]
    if not found:
        raise SystemExit('LỖI: không tìm thấy adb.exe của Arduino App Lab. Mở App Lab một lần, hoặc dùng --adb.')
    return found[-1]


def host_path(path, adb_executable):
    if str(adb_executable).lower().endswith('.exe') and shutil.which('wslpath'):
        return subprocess.run(['wslpath', '-w', str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return str(path)


class Adb:
    def __init__(self, executable):
        self.executable = executable
        self.env = dict(os.environ)
        for name in ('ANDROID_SERIAL', 'ANDROID_TRANSPORT_ID', 'ADB_SERVER_SOCKET',
                     'ANDROID_ADB_SERVER_ADDRESS', 'ANDROID_ADB_SERVER_PORT', 'ADB_TRACE'):
            self.env.pop(name, None)
        self.serial = None

    def run(self, *args, timeout=15, stdin=None):
        try:
            r = subprocess.run([self.executable, *args], input=stdin, capture_output=True, text=True,
                               encoding='utf8', errors='replace', timeout=timeout, env=self.env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BenchError(f'ADB không chạy được hoặc quá thời gian ({args[:3]}); kiểm tra cáp USB-C.') from exc
        if r.returncode:
            raise BenchError((r.stderr or r.stdout).strip()[:400] or f'Lệnh ADB lỗi: {args}')
        return r.stdout

    def connect(self):
        serial = self.run('-d', 'get-serialno').strip()
        if not serial or serial == 'unknown':
            raise BenchError('Chưa thấy board qua USB-C (adb -d get-serialno).')
        ident = self.run('-s', serial, 'shell', 'cat /proc/device-tree/model /proc/device-tree/compatible').lower()
        if 'ventuno q' not in ident and 'arduino,monza' not in ident:
            raise BenchError('Thiết bị USB đang cắm không phải Arduino Ventuno Q.')
        self.serial = serial
        return serial

    def script(self, bash_source, timeout=180):
        return self.run('-s', self.serial, 'shell', '-T', 'bash', '-s', stdin=bash_source, timeout=timeout)

    def python(self, python, source, args=(), timeout=180):
        return self.run('-s', self.serial, 'shell', '-T', python, '-u', '-', *args, stdin=source, timeout=timeout)

    def reverse_list(self):
        out = {}
        for line in self.run('-s', self.serial, 'reverse', '--list').splitlines():
            f = line.split()
            if len(f) >= 3:
                out[f[-2]] = f[-1]
        return out

    def add_reverse(self, remote, local):
        r, l = f'tcp:{remote}', f'tcp:{local}'
        existing = self.reverse_list().get(r)
        if existing is not None:
            if existing != l:
                raise BenchError(f'Cổng {r} trên board đang trỏ chỗ khác ({existing}).')
            return False
        self.run('-s', self.serial, 'reverse', '--no-rebind', r, l)
        return True

    def remove_reverse(self, remote):
        self.run('-s', self.serial, 'reverse', '--remove', f'tcp:{remote}')

    def push(self, source, destination, timeout=600):
        self.run('-s', self.serial, 'shell', f'mkdir -p {destination}')
        return self.run('-s', self.serial, 'push', host_path(source, self.executable), destination, timeout=timeout)

    def pull(self, source, destination, timeout=120):
        Path(destination).mkdir(parents=True, exist_ok=True)
        return self.run('-s', self.serial, 'pull', source, host_path(destination, self.executable), timeout=timeout)


class LocalBoard:
    """--rehearsal: đóng vai adb nhưng "board" là laptop này (thư mục app giả ở runtime/rehearsal-board/)."""

    def __init__(self):
        self.serial = 'rehearsal'
        self.apps = ROOT / 'runtime' / 'rehearsal-board' / 'ArduinoApps'

    def connect(self):
        return self.serial

    def script(self, bash_source, timeout=180):
        return subprocess.run(['bash', '-s'], input=bash_source, capture_output=True, text=True,
                              timeout=timeout).stdout

    def python(self, python, source, args=(), timeout=180):
        r = subprocess.run([sys.executable, '-u', '-', *args], input=source, capture_output=True, text=True,
                           timeout=timeout)
        if r.returncode:
            raise BenchError(r.stderr[-400:])
        return r.stdout

    def add_reverse(self, remote, local):
        return False if remote == local else self._alias(remote, local)

    def _alias(self, remote, local):
        raise BenchError('rehearsal: chỉ hỗ trợ cổng trùng nhau (không có adb reverse)')

    def remove_reverse(self, remote):
        pass

    def push(self, source, destination, timeout=600):
        dest = self.apps / Path(source).name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(source, dest)

    def pull(self, source, destination, timeout=120):
        src = self.apps / APP_DIR_NAME / 'results'
        Path(destination).mkdir(parents=True, exist_ok=True)
        if src.exists():
            shutil.copytree(src, Path(destination) / 'results', dirs_exist_ok=True)


# ---------- thư mục evidence ----------

def _latest_file(args) -> Path:
    return LATEST.with_name('board-bench-rehearsal-latest.txt') if args.rehearsal else LATEST


def evidence_dir(args, new=False) -> Path:
    latest = _latest_file(args)
    if args.out:
        out = Path(args.out)
    elif not new and latest.exists() and Path(latest.read_text().strip()).exists():
        out = Path(latest.read_text().strip())
    elif args.rehearsal:      # số liệu rehearsal không phải evidence: để trong runtime/
        out = ROOT / 'runtime' / 'bench-rehearsal' / f'board-bench-rehearsal-{datetime.now():%Y%m%d-%H%M%S}'
    else:
        out = ROOT / 'docs' / 'evidence' / f'board-bench-{datetime.now():%Y%m%d-%H%M%S}'
    out.mkdir(parents=True, exist_ok=True)
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(str(out))
    return out


# ---------- 1. kiểm kê ----------

INVENTORY = r'''
echo "== identity"; cat /proc/device-tree/model 2>/dev/null; echo; uname -a; head -3 /etc/os-release 2>/dev/null
echo "== time (board unix)"; date +%s.%N
echo "== cpu / ram / disk"; nproc; free -h; df -h /home / 2>/dev/null
echo "== python"; command -v python3; python3 --version 2>&1
for py in /home/arduino/*/venv/bin/python /home/arduino/*/.venv/bin/python /home/arduino/*/*/venv/bin/python; do
  [ -x "$py" ] || continue
  echo "-- $py"
  "$py" - <<'PY' 2>&1
import sys; print('python', sys.version.split()[0])
for mod in ('onnxruntime', 'torch', 'lerobot', 'numpy', 'transformers'):
    try:
        m = __import__(mod)
        extra = m.get_available_providers() if mod == 'onnxruntime' else ''
        print(mod, getattr(m, '__version__', '?'), extra)
    except Exception as e:
        print(mod, '-', type(e).__name__)
PY
done
echo "== npu"; ls /dev 2>/dev/null | grep -i -E "fastrpc|adsprpc|dsp|qcom|kgsl" | head; timeout 60 find /usr /opt /home -name "libQnnHtp*.so" 2>/dev/null | head -5
echo "== app lab apps"; ls -la /home/arduino/ArduinoApps 2>/dev/null
echo "== model files"; timeout 90 find /home/arduino -maxdepth 7 \( -iname "*xvla*" -o -iname "*libero*" -o -iname "*florence*" -o -name "*.onnx" -o -name "*.onnx.data" -o -name "*.safetensors" -o -name "*.pt" -o -name "*.bin" -o -iname "*DEPLOY*" -o -iname "README*" \) -not -path "*/site-packages/*" -not -path "*/node_modules/*" -not -path "*/.git/*" -printf "%10s  %p\n" 2>/dev/null | head -200
echo "== hf cache"; ls /home/arduino/.cache/huggingface/hub 2>/dev/null
echo "== home sizes"; du -sh /home/arduino/* 2>/dev/null | sort -h | tail -20
echo "== adb reverse seen from board"; ss -ltn 2>/dev/null | grep -E ":(5050|18000|18001)\b" || true
'''


def cmd_inventory(board, args):
    out = evidence_dir(args)
    say('Kiểm kê board (có thể mất 1–2 phút)...')
    t = time.time()
    text = board.script(INVENTORY, timeout=300)
    laptop_now = time.time()
    path = out / 'inventory.txt'
    path.write_text(f'# laptop unix time at end: {laptop_now:.3f}  (took {laptop_now - t:.1f}s)\n' + text, encoding='utf8')
    found = [ln for ln in text.splitlines() if ln.strip().endswith(('.onnx', '.safetensors', '.onnx.data', '.pt'))]
    say(f'Đã lưu {path} — {len(found)} file model (.onnx/.safetensors/.pt).')
    return path


# ---------- 2. USB-C ----------

class _Blob(BaseHTTPRequestHandler):
    cache: dict[int, bytes] = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == '/ping':
            body = str(time.time_ns()).encode()
        elif url.path == '/blob':
            size = min(int(parse_qs(url.query).get('size', ['0'])[0]), 5_000_000)
            body = self.cache.setdefault(size, os.urandom(size))
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def cmd_usb(board, args):
    out = evidence_dir(args)
    server = ThreadingHTTPServer(('127.0.0.1', USB_PORT), _Blob)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    added = []
    try:
        if board.add_reverse(USB_PORT, USB_PORT):
            added.append(USB_PORT)
        try:                                    # observation thật nếu server simulation đang chạy ở 8000
            if not args.rehearsal and board.add_reverse(18000, 8000):
                added.append(18000)
        except BenchError as exc:
            say(f'Bỏ qua đo observation thật: {exc}')
        say('Đo USB-C: RTT, lệch đồng hồ, tốc độ tải ảnh...')
        obs_port = '8000' if args.rehearsal else '18000'
        text = board.python(args.board_python, (HERE / 'host_probe.py').read_text(encoding='utf8'),
                            ('--port', str(USB_PORT), '--obs-port', obs_port), timeout=300)
    finally:
        for port in added:
            try:
                board.remove_reverse(port)
            except BenchError:
                pass
        server.shutdown()
        server.server_close()
    line = next((ln for ln in text.splitlines() if ln.startswith('PROBE_RESULT ')), None)
    if line is None:
        raise BenchError('host_probe không in PROBE_RESULT:\n' + text[-800:])
    data = json.loads(line[len('PROBE_RESULT '):])
    data['laptop_time_after'] = time.time()
    path = out / 'usb.json'
    path.write_text(json.dumps(data, indent=1), encoding='utf8')
    say(f'Đã lưu {path}: RTT median {data["rtt_ms"]["median"]} ms, '
        f'laptop-board {data["clock"]["laptop_minus_board_ms"]} ms, '
        f'250 KB = {data["blobs"]["250000"]["ms"]["median"]} ms')
    return path


# ---------- 3. Bridge/RPC: app App Lab ----------

def stage_app() -> Path:
    stage = ROOT / 'runtime' / 'bench-stage' / APP_DIR_NAME
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(HERE / 'bench_app', stage, ignore=shutil.ignore_patterns('__pycache__', 'results'))
    for name in ('franka_mcu.h', 'franka_mcu.cpp'):       # một nguồn firmware duy nhất
        shutil.copy2(ROOT / 'fw' / 'sketch' / name, stage / 'sketch' / name)
    return stage


def cmd_push_bench(board, args):
    stage = stage_app()
    say(f'Chép app "Libero Bench" lên board: {BOARD_APPS}/{APP_DIR_NAME}')
    board.push(stage, BOARD_APPS)
    if args.rehearsal:
        say('rehearsal: chạy app ngay trên laptop với Bridge giả (MCU giả = lõi firmware)...')
        run_bench_locally(board.apps / APP_DIR_NAME)
    else:
        say('XONG. Bây giờ: mở App Lab -> chọn app "Libero Bench" -> bấm Run. Đợi dòng BENCH_DONE trong console '
            '(khoảng 30 giây), rồi chạy: python board_bench/board_bench.py pull-bench')


def run_bench_locally(app_dir: Path):
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(app_dir / 'python'))
    import bench_logic
    from mcu_link import FakeMcu

    class FakeBridge:
        def __init__(self):
            self.mcu = FakeMcu()

        def call(self, method, *params, timeout=1.0):
            if method == 'bench_echo':
                if len(params[0]) > 41:                 # giả lập giới hạn ~256 byte của RPClite
                    raise TimeoutError('no reply (payload too large)')
                return list(params[0])
            if method == 'bench_uptime':
                return [self.mcu.now_ms()]
            if method == 'franka_mcu_v1':
                return self.mcu.call(list(params[0]), timeout)
            raise ValueError(method)

    bridge = FakeBridge()
    try:
        path = bench_logic.run_all(bridge, app_dir / 'results', log=lambda m: print('   ' + m, flush=True))
    finally:
        bridge.mcu.close()
    say(f'rehearsal: kết quả {path}')


def cmd_pull_bench(board, args):
    out = evidence_dir(args)
    say('Lấy kết quả Libero Bench từ board...')
    board.pull(f'{BOARD_APPS}/{APP_DIR_NAME}/results', out / 'bridge-raw')
    files = sorted((out / 'bridge-raw').rglob('bridge_bench_*.json'))
    if not files:
        raise BenchError('Chưa có kết quả. Đã bấm Run app "Libero Bench" trong App Lab và thấy BENCH_DONE chưa?')
    shutil.copy2(files[-1], out / 'bridge.json')
    say(f'Đã lưu {out / "bridge.json"} (từ {files[-1].name})')
    return out / 'bridge.json'


# ---------- 4. tóm tắt ----------

def _load(path: Path):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else None


def build_report(out: Path, rehearsal: bool) -> str:
    usb, bridge = _load(out / 'usb.json'), _load(out / 'bridge.json')
    inv = (out / 'inventory.txt').read_text(encoding='utf8') if (out / 'inventory.txt').exists() else None
    L = [f'# Đo VENTUNO Q — {out.name}', '']
    if rehearsal:
        L += ['> **REHEARSAL**: "board" là laptop, Bridge là MCU giả. Số liệu dưới đây chỉ kiểm tra script, '
              '**không phải số đo board**.', '']
    L += ['| Hạng mục | Kết quả | Giả định trong contract v1.1 | Đánh giá |', '|---|---|---|---|']

    def row(name, value, assumed, verdict):
        L.append(f'| {name} | {value} | {assumed} | {verdict} |')

    if bridge:
        sw = bridge['size_sweep']['max_ok_ints']
        per_part = max(0, min(8, (sw - 6) // 7))
        row('Gói Bridge lớn nhất (int32, 5 byte/số)', f'{sw} số', '≥ 34 số (PART 4 điểm)',
            'OK' if sw >= 34 else f'**KHÔNG ĐỦ** → giảm MAX_POINTS_PER_PART xuống {per_part}')
        row('Điểm tối đa mỗi PART theo số đo', per_part, '4', 'có thể tăng' if per_part > 4 else ('giữ 4' if per_part == 4 else '**phải giảm**'))
        e3 = bridge['latency']['echo_3']['ms']
        e34 = bridge['latency']['echo_34']['ms']
        row('Độ trễ RPC 3 số (giống PULL)', f'median {e3.get("median")} ms, p95 {e3.get("p95")}, max {e3.get("max")}',
            '≪ 50 ms', 'OK' if e3.get('p95', 99) < 25 else ('sát' if e3.get('p95', 99) < 50 else '**quá chậm** → PULL nhiều điểm/lần'))
        row('Độ trễ RPC 34 số (gói PART)', f'median {e34.get("median")} ms, p95 {e34.get("p95")}', '—', '')
        row('Số lần gọi RPC mỗi giây', bridge['throughput']['calls_per_s'], '≥ 40/s (20 điểm + poll)',
            'OK' if bridge['throughput']['calls_per_s'] >= 40 else '**thấp**')
        row('Lệch đồng hồ MCU − IQ8', f'{bridge["clock"]["offset_ms"]} ms (±{bridge["clock"]["uncertainty_ms"]})', '—', 'dùng để đổi mcu_ms sang giờ IQ8')
        fr = bridge.get('franka', {})
        if 'error' in fr:
            row('Firmware franka_mcu trên STM32', fr['error'], 'chạy được', '**LỖI**')
        else:
            st = fr.get('stream', {})
            sub = fr.get('submit', {})
            row('Firmware: PROBE / OPEN', f'firmware {fr.get("probe", {}).get("firmware")}, OPEN code {fr.get("open_code")}', '10100, 0',
                'OK' if fr.get('open_code') == 0 else '**LỖI**')
            row('Firmware: chặn chunk nhảy 30 cm', f'code {fr.get("reject_code_step")}', '13 STEP_TOO_LARGE',
                'OK' if fr.get('reject_code_step') == 13 else '**SAI**')
            row('Firmware: gửi chunk 30 điểm', f'code {sub.get("code")}, {sub.get("rpc_calls")} lần gọi, {sub.get("ms")} ms',
                '10 lần gọi', 'OK' if sub.get('code') == 0 else '**LỖI**')
            row('Firmware: điểm nhận được', f'{st.get("points")}/30, đúng thứ tự: {st.get("in_order")}', '30, đúng thứ tự',
                'OK' if st.get('points') == 30 and st.get('in_order') else '**SAI**')
            mi = st.get('mcu_interval_ms', {})
            row('Firmware: khoảng cách lịch phát (mcu_ms)', f'median {mi.get("median")}, min {mi.get("min")}, max {mi.get("max")} ms',
                '50 ms', 'OK' if mi.get('min') == 50 and mi.get('max') == 50 else 'kiểm tra')
            ai = st.get('arrival_interval_ms', {})
            row('Gateway nhận điểm (khoảng cách)', f'median {ai.get("median")}, max {ai.get("max")} ms', '≈ 50 ms', '')
            la = st.get('lateness_ms', {})
            row('Trễ từ lúc đến hạn tới lúc IQ8 nhận', f'median {la.get("median")}, p95 {la.get("p95")}, max {la.get("max")} ms',
                '< 300 ms (outbox 6 điểm)', 'OK' if la.get('max', 0) < 300 else '**nguy cơ OUTBOX_OVERFLOW**')
            stall = fr.get('stall_test', {})
            row('Firmware: IQ8 ngừng kéo 0,8 s', f'state {stall.get("state")}, hold_reason {stall.get("hold_reason")}',
                'HOLD (0), OUTBOX_OVERFLOW (4)', 'OK' if stall.get('state') == 0 and stall.get('hold_reason') == 4 else '**SAI**')
    else:
        row('Bridge/RPC + firmware', 'chưa đo', '—', 'chạy push-bench → Run → pull-bench')
    if usb:
        row('USB-C RTT', f'median {usb["rtt_ms"]["median"]} ms', '—', '')
        row('Lệch đồng hồ laptop − board', f'{usb["clock"]["laptop_minus_board_ms"]} ms (±{usb["clock"]["uncertainty_ms"]})',
            '~1000 ms (Sprint 1)', '')
        b = usb['blobs']['250000']
        row('Tải 250 KB qua USB-C (≈ 1 obs PNG)', f'{b["ms"]["median"]} ms ({b["mbit_s"]} Mbit/s)', '—',
            'OK' if b['ms']['median'] < 150 else 'chậm → cân nhắc --encoding jpeg')
        for enc, o in usb.get('observation', {}).items():
            row(f'/api/observation ({enc}) thật', o.get('error') or f'{o["ms"]["median"]} ms, {o["json_bytes"]} byte', '—', '')
    else:
        row('USB-C', 'chưa đo', '—', 'chạy usb')
    if inv:
        models = [ln.strip() for ln in inv.splitlines() if ln.strip().endswith(('.onnx', '.safetensors', '.onnx.data', '.pt'))]
        L += ['', '## Model tìm thấy trên board', ''] + ([f'- `{m}`' for m in models[:40]] or ['- (không thấy)'])
        L += ['', 'Toàn bộ kiểm kê: `inventory.txt`.']
    L += ['', f'Tạo lúc {datetime.now():%Y-%m-%d %H:%M:%S}. Dữ liệu gốc: `usb.json`, `bridge.json`, `inventory.txt`.']
    return '\n'.join(L) + '\n'


def cmd_report(board, args):
    out = evidence_dir(args)
    text = build_report(out, args.rehearsal or 'rehearsal' in out.name)
    (out / 'SUMMARY.md').write_text(text, encoding='utf8')
    print(text)
    say(f'Đã lưu {out / "SUMMARY.md"}')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('command', choices=('inventory', 'usb', 'push-bench', 'pull-bench', 'report', 'all'))
    p.add_argument('--adb', help='đường dẫn adb.exe (mặc định: adb của Arduino App Lab)')
    p.add_argument('--board-python', default='python3', help='python trên host IQ8 dùng cho phép đo USB')
    p.add_argument('--out', help='thư mục evidence (mặc định: lần đo mới nhất)')
    p.add_argument('--rehearsal', action='store_true', help='chạy thử không cần board')
    args = p.parse_args(argv)
    board = LocalBoard() if args.rehearsal else Adb(find_adb(args.adb))
    try:
        board.connect()
        if args.command == 'all':
            evidence_dir(args, new=True)
            cmd_inventory(board, args)
            cmd_usb(board, args)
            cmd_push_bench(board, args)
            if args.rehearsal:
                cmd_pull_bench(board, args)
                cmd_report(board, args)
        else:
            if args.command in ('inventory', 'usb') and not args.out and not _latest_file(args).exists():
                evidence_dir(args, new=True)
            {'inventory': cmd_inventory, 'usb': cmd_usb, 'push-bench': cmd_push_bench,
             'pull-bench': cmd_pull_bench, 'report': cmd_report}[args.command](board, args)
    except BenchError as exc:
        say(f'LỖI: {exc}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
