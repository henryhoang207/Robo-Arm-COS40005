#!/usr/bin/env python3
"""Chạy runner IQ8 thật: X-VLA trên NPU -> STM32 (franka_mcu) -> LIBERO trên laptop, qua một cáp USB-C. Chạy trên LAPTOP.

Trước đó, ở terminal khác: `bash run_wsl.sh server --record` (simulation LIBERO trên laptop).

  python board_runner/deploy_runner.py --suite libero_spatial --task-id 0              # qua STM32 (mặc định)
  python board_runner/deploy_runner.py --suite libero_object --task-id 0 --path direct # bỏ qua STM32 để so sánh

Các bước: chép app "Libero Runner" lên ~/ArduinoApps/libero-runner (hardlink model của app xvla-libero-npu, chép engine
NPU của nhóm AI) -> adb reverse 5050 / 18000->8000 -> relay Unix socket trên host -> `arduino-app-cli app start`
(lần đầu cài gói Python + biên dịch/nạp firmware, vài phút) -> theo dõi log tới RUN_DONE -> dừng app -> lấy kết quả.
Evidence: docs/evidence/board-runner-<thời-gian>/ (SUMMARY.md, run.json, app.log, sim_run.jsonl).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'board_bench'))
from board_bench import Adb, BenchError, find_adb, say  # noqa: E402

BOARD_APPS = '/home/arduino/ArduinoApps'
APP_NAME = 'libero-runner'
APP_ID = f'user:{APP_NAME}'
APP_DIR = f'{BOARD_APPS}/{APP_NAME}'
AI_APP = f'{BOARD_APPS}/xvla-libero-npu'


def stage(cfg: dict) -> Path:
    st = ROOT / 'runtime' / 'runner-stage' / APP_NAME
    if st.exists():
        shutil.rmtree(st)
    shutil.copytree(HERE / 'app', st, ignore=shutil.ignore_patterns('__pycache__'))
    (st / 'sketch').mkdir()
    for f in ('sketch.ino', 'sketch.yaml', 'franka_mcu.h', 'franka_mcu.cpp'):   # firmware chính, một nguồn
        shutil.copy2(ROOT / 'fw' / 'sketch' / f, st / 'sketch' / f)
    for f in ('runner.py', 'contract.py', 'mcu_link.py'):                         # cùng code đã test trên laptop
        shutil.copy2(ROOT / f, st / 'python' / f)
    (st / 'config.json').write_text(json.dumps(cfg, indent=1), encoding='utf8')
    return st


PREPARE = f'''
set -e
cd {APP_DIR}
mkdir -p models results runtime
for f in {AI_APP}/models/*; do ln -f "$f" models/; done
cp {AI_APP}/python/main.py python/xvla_npu_engine.py
echo "ENGINE_SHA256 $(sha256sum python/xvla_npu_engine.py | cut -d' ' -f1)"
echo "MODELS $(ls models | wc -l) files, $(du -shL models | cut -f1)"
arduino-app-cli app ps 2>&1 || true
'''


def server_ok(port=8000) -> dict:
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=3) as r:
        return json.load(r)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--suite', default='libero_spatial')
    p.add_argument('--task-id', type=int, default=0)
    p.add_argument('--init-state', type=int, default=0)
    p.add_argument('--seed', type=int, default=1000)
    p.add_argument('--cycles', type=int, default=30)
    p.add_argument('--path', choices=('mcu', 'direct'), default='mcu')
    p.add_argument('--adb')
    p.add_argument('--board-python', default='python3')
    p.add_argument('--timeout', type=float, default=1500, help='tối đa (s) từ lúc start app tới RUN_DONE')
    p.add_argument('--keep-running', action='store_true', help='không dừng app sau khi chạy xong')
    p.add_argument('--wait', action='store_true',
                   help='chế độ chờ lệnh: app nối vào sim rồi chờ Backend reset + start; chạy tới khi Ctrl+C')
    p.add_argument('--policy', choices=('xvla', 'wiggle'), default='xvla',
                   help='wiggle: vòng tròn 3 cm không dùng NPU, chạy dài và tất định (cho test lỗi)')
    p.add_argument('--fault', choices=('', 'jump', 'crc'), default='',
                   help='chèn lỗi có chủ đích ở vòng --fault-cycle: jump = nhảy 30 cm, crc = CRC sai')
    p.add_argument('--fault-cycle', type=int, default=2)
    p.add_argument('--out', help='thư mục evidence (mặc định docs/evidence/board-runner-<thời-gian>)')
    p.add_argument('--stop-other-apps', action='store_true',
                   help='cho phép dừng app App Lab khác đang chạy (vd. xvla-libero-npu của nhóm AI)')
    args = p.parse_args(argv)

    try:
        state = server_ok()
    except Exception as exc:  # noqa: BLE001
        say(f'LỖI: server simulation chưa chạy trên laptop (http://127.0.0.1:8000): {exc}. '
            'Chạy trước: bash run_wsl.sh server --record')
        return 1
    token = (ROOT / 'runtime' / '.board-token').read_text().strip()
    out = Path(args.out) if args.out else ROOT / 'docs' / 'evidence' / f'board-runner-{datetime.now():%Y%m%d-%H%M%S}'
    out.mkdir(parents=True, exist_ok=True)
    adb = Adb(find_adb(args.adb))
    relay = logs = None
    added = []
    try:
        adb.connect()
        run_tag = f'{datetime.now():%Y%m%d-%H%M%S}-{args.path}'
        cfg = {'suite': args.suite, 'task_id': args.task_id, 'init_state': args.init_state, 'seed': args.seed,
               'cycles': args.cycles, 'path': args.path, 'token': token, 'encoding': 'png', 'run_tag': run_tag,
               'policy': args.policy, 'fault': args.fault, 'fault_cycle': args.fault_cycle, 'wait': args.wait}
        st = stage(cfg)
        say(f'Chép app lên board: {APP_DIR}')
        adb.push(st, BOARD_APPS)
        prep = adb.script(PREPARE, timeout=120)
        print(prep.strip(), flush=True)
        (out / 'prepare.txt').write_text(prep, encoding='utf8')
        for name in ('libero-bench', APP_NAME):     # app của mình (vd. còn sót sau khi rút cáp) — dừng trước khi start
            subprocess.run([adb.executable, '-s', adb.serial, 'shell', f'arduino-app-cli app stop user:{name}'],
                           capture_output=True, timeout=120, env=adb.env)
        # App Lab chỉ chạy một app một lúc. App của người khác (vd. xvla-libero-npu của nhóm AI) chỉ được dừng
        # khi người dùng cho phép rõ ràng bằng --stop-other-apps.
        ps = subprocess.run([adb.executable, '-s', adb.serial, 'shell', 'arduino-app-cli app ps'],
                            capture_output=True, text=True, timeout=60, env=adb.env).stdout
        others = [ln.split()[0] for ln in ps.splitlines()[1:]
                  if ' running ' in f' {ln} ' and not ln.startswith((APP_ID, 'user:libero-bench'))]
        if others:
            if not args.stop_other_apps:
                raise BenchError(f'App khác đang chạy trên board: {others}. App Lab chỉ chạy một app một lúc. '
                                 'Dừng nó trước (hỏi người đang dùng), hoặc chạy lại với --stop-other-apps.')
            for other in others:
                say(f'Dừng app {other} (đã cho phép bằng --stop-other-apps)')
                subprocess.run([adb.executable, '-s', adb.serial, 'shell', f'arduino-app-cli app stop {other}'],
                               capture_output=True, timeout=120, env=adb.env)
            (out / 'stopped_other_apps.txt').write_text('\n'.join(others) + '\n', encoding='utf8')
        for remote, local in ((5050, 5050), (18000, 8000)):
            if adb.add_reverse(remote, local):
                added.append(remote)
        relay = subprocess.Popen([adb.executable, '-s', adb.serial, 'shell', '-T', args.board_python, '-u', '-',
                                  '--app-dir', APP_DIR], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, env=adb.env)
        relay.stdin.write((HERE / 'host_relay.py').read_text(encoding='utf8'))
        relay.stdin.close()
        line = relay.stdout.readline()
        while line and 'RELAY_READY' not in line:
            print('  ' + line.rstrip(), flush=True)
            line = relay.stdout.readline()
        if 'RELAY_READY' not in line:
            raise BenchError('relay trên host IQ8 không khởi động được')
        threading.Thread(target=lambda: [print('  [relay] ' + ln.rstrip(), flush=True) for ln in relay.stdout],
                         daemon=True).start()
        say(f'Khởi động app {APP_ID} (lần đầu: cài gói + nạp firmware, có thể vài phút)...')
        t0 = time.monotonic()
        r = subprocess.run([adb.executable, '-s', adb.serial, 'shell', f'arduino-app-cli app start {APP_ID}'],
                           capture_output=True, text=True, timeout=args.timeout, env=adb.env)
        (out / 'app_start.txt').write_text(r.stdout + r.stderr, encoding='utf8')
        print((r.stdout + r.stderr).strip()[-1500:], flush=True)
        if r.returncode:
            raise BenchError('arduino-app-cli app start thất bại (xem app_start.txt)')
        say(f'App đã chạy sau {time.monotonic() - t0:.0f}s. Theo dõi log...')
        logs = subprocess.Popen([adb.executable, '-s', adb.serial, 'shell', f'arduino-app-cli app logs {APP_ID} --follow'],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=adb.env)
        app_log, result = [], None
        deadline = time.monotonic() + args.timeout
        if args.wait:
            say('CHẾ ĐỘ CHỜ LỆNH: Backend dùng /api/operator/reset rồi /api/operator/start. Ctrl+C để dừng app.')
        try:
            for ln in logs.stdout:
                app_log.append(ln)
                print('  [app] ' + ln.rstrip(), flush=True)
                if f'RUN_DONE {run_tag}' in ln or f'RUN_FAILED {run_tag}' in ln:   # bỏ qua log của lượt trước
                    result = ln.strip()
                    break
                if not args.wait and time.monotonic() > deadline:
                    break
        except KeyboardInterrupt:
            result = f'WAIT_STOPPED {run_tag}: {sum(f"EPISODE_DONE {run_tag}" in x for x in app_log)} episode(s)'
        if args.wait and result is None:
            result = f'WAIT_ENDED {run_tag}'
        (out / 'app.log').write_text(''.join(app_log), encoding='utf8')
        if result is None:
            raise BenchError('không thấy RUN_DONE/RUN_FAILED trong log app')
        adb.pull(f'{APP_DIR}/results', out / 'results-raw')
        runs = sorted((out / 'results-raw').rglob(f'run_{run_tag}.json'))
        if runs:
            shutil.copy2(runs[-1], out / 'run.json')
            write_summary(out, json.loads(runs[-1].read_text(encoding='utf8')), result)
        say(result)
        return 0 if ('RUN_DONE' in result or result.startswith('WAIT_')) else 1
    except (BenchError, subprocess.TimeoutExpired) as exc:
        say(f'LỖI: {exc}')
        return 1
    finally:
        if logs is not None:
            logs.terminate()
        if not args.keep_running and adb.serial:
            subprocess.run([adb.executable, '-s', adb.serial, 'shell', f'arduino-app-cli app stop {APP_ID}'],
                           capture_output=True, timeout=120, env=adb.env)
        if relay is not None:
            relay.terminate()
            subprocess.run([adb.executable, '-s', adb.serial, 'shell', f'pkill -f "app-dir {APP_DIR}"'],
                           capture_output=True, timeout=30, env=adb.env)
        for port in added:
            try:
                adb.remove_reverse(port)
            except BenchError:
                pass
        copy_sim_log(out)
        say(f'Evidence: {out}')


def copy_sim_log(out: Path):
    run = out / 'run.json'
    if run.exists():
        run_id = json.loads(run.read_text(encoding='utf8')).get('run_id')
        src = ROOT / 'runtime' / 'runs' / f'{run_id}.jsonl'
        if run_id and src.exists():
            shutil.copy2(src, out / 'sim_run.jsonl')
        vids = sorted((ROOT / 'runtime' / 'videos').glob(f'*{run_id}.mp4')) if run_id else []
        if vids:
            shutil.copy2(vids[-1], out / vids[-1].name)


def write_summary(out: Path, run: dict, result: str):
    cyc = [c for c in run.get('cycles', []) if 'exec_ms' in c]
    L = [f'# Runner IQ8 trên VENTUNO Q — {out.name}', '',
         f'- Đường lệnh: **{run.get("path")}** (`mcu` = qua STM32 franka_mcu, `direct` = gửi thẳng)',
         f'- Model: X-VLA LIBERO W8A16 trên NPU Hexagon (engine của nhóm AI), init {run.get("engine_init_ms")}',
         f'- Task: {run.get("config")}', f'- Kết quả: `{result}`', f'- MCU: {run.get("mcu")}', '',
         '| Vòng | NPU tổng (ms) | vision | bart | core10 | lấy obs (ms) | gửi chunk (ms) | chạy chunk (ms) | bước | trạng thái |',
         '|---|---|---|---|---|---|---|---|---|---|']
    for c in cyc:
        n = c.get('npu', {})
        L.append(f'| {c["cycle"]} | {n.get("total_ms")} | {n.get("vision_2v_ms")} | {n.get("bart_ms")} | {n.get("core10_ms")} '
                 f'| {c["obs_ms"]} | {c.get("mcu_submit_ms", c["send_ms"])} | {c["exec_ms"]} | {c["step"]} | {c["status"]} |')
    (out / 'SUMMARY.md').write_text('\n'.join(L) + '\n', encoding='utf8')


if __name__ == '__main__':
    sys.exit(main())
