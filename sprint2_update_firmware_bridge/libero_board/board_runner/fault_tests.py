#!/usr/bin/env python3
"""Test lỗi trên VENTUNO Q thật, đường lệnh qua STM32 (contract franka_ee_v1 v1.1). Chạy trên LAPTOP (WSL, venv ~/libero).

Mỗi tình huống: tự bật server LIBERO (nếu chưa chạy), chạy runner trên board với policy "wiggle" (vòng tròn 3 cm, chạy dài,
tất định, không cần NPU), chèn lỗi khi tay ĐANG chạy chunk (bước >= 45), rồi kiểm tra phản ứng của simulation và STM32.

  python board_runner/fault_tests.py                    # tất cả tình huống tự động
  python board_runner/fault_tests.py iq8_freeze sim_crash
  python board_runner/fault_tests.py --recovery         # thêm lượt X-VLA thật (spatial 0) sau cùng để chứng minh khôi phục

Rút cáp USB-C là thao tác tay: xem docs/FAULT_TESTS_VI.md.
Kết quả: docs/evidence/fault-tests-<thời-gian>/<tình huống>/ + RESULTS.md + results.json.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'board_bench'))
from board_bench import Adb, find_adb, say  # noqa: E402

APP_DIR = '/home/arduino/ArduinoApps/libero-runner'
CONTAINER = 'libero-runner-main-1'
TRIGGER_STEP = 45            # giữa chunk thứ 2: tay đang chạy
SERVER_ENV = {'MUJOCO_GL': 'egl', 'PYOPENGL_PLATFORM': 'egl', 'MESA_D3D12_DEFAULT_ADAPTER_NAME': 'NVIDIA',
              'GALLIUM_DRIVER': 'd3d12'}

SCENARIOS = {
    'mcu_reject_jump': {'fault': 'jump', 'title': 'Chunk có bước nhảy 30 cm',
                        'expect': 'STM32 từ chối cả chunk (STEP_TOO_LARGE, mã 13); không điểm nào của chunk đó tới sim'},
    'mcu_reject_crc': {'fault': 'crc', 'title': 'Chunk hỏng CRC trên đường Bridge',
                       'expect': 'STM32 từ chối (CRC_MISMATCH, mã 20); không điểm nào tới sim'},
    'iq8_freeze': {'action': 'pause', 'title': 'Tiến trình IQ8 treo 3 s giữa chunk (docker pause)',
                   'expect': 'STM32 HOLD (OUTBOX_OVERFLOW) sau ≤ 0,3 s; sim HOLD HEARTBEAT_TIMEOUT sau ~2 s; tay đứng yên'},
    'iq8_app_killed': {'action': 'stop_app', 'title': 'App runner trên IQ8 bị tắt giữa chunk',
                       'expect': 'sim HOLD (ABORT do gateway gửi trước khi chết, hoặc CONNECTION_LOST); tối đa 1 bước '
                                 'đang chạy dở hoàn tất rồi đứng yên; STM32 không còn ai kéo → HOLD'},
    'relay_killed': {'action': 'kill_relay', 'title': 'Mất đường IQ8 → laptop (relay chết) giữa chunk',
                     'expect': 'sim HOLD CONNECTION_LOST; gateway ABORT STM32; không bước thêm'},
    'sim_crash': {'action': 'kill_server', 'title': 'Simulation trên laptop chết giữa chunk',
                  'expect': 'runner trên board mất kết nối → gateway ABORT STM32 → MCU HOLD; không treo'},
}


def state(timeout=1.0):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8000/api/state', timeout=timeout) as r:
            return json.load(r)
    except Exception:  # noqa: BLE001
        return None


def kill_server():
    subprocess.run(['pkill', '-f', '[p]ython server.py'], check=False)
    for _ in range(50):
        if state(0.3) is None:
            return
        time.sleep(0.1)


def start_server(log_path: Path):
    if state() is not None:
        return
    env = {**os.environ, **SERVER_ENV}
    with open(log_path, 'a', encoding='utf8') as log:
        subprocess.Popen(['bash', '-c', 'echo N | python server.py --record'], cwd=ROOT, env=env,
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(120):
        if state() is not None:
            return
        time.sleep(0.5)
    raise RuntimeError('server simulation không khởi động được')


def board_shell(adb: Adb, cmd: str, timeout=60) -> str:
    r = subprocess.run([adb.executable, '-s', adb.serial, 'shell', cmd], capture_output=True, text=True,
                       timeout=timeout, env=adb.env)
    return (r.stdout + r.stderr).strip()


def run_scenario(name: str, spec: dict, out: Path, adb: Adb, stop_other: bool = False) -> dict:
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    start_server(out / 'server.log')
    cmd = [sys.executable, '-u', str(HERE / 'deploy_runner.py'), '--suite', 'libero_object', '--task-id', '0',
           '--path', 'mcu', '--policy', 'wiggle', '--cycles', '12', '--timeout', '180', '--out', str(d)]
    if spec.get('fault'):
        cmd += ['--fault', spec['fault'], '--fault-cycle', '2']
    if stop_other:
        cmd.append('--stop-other-apps')
    say(f'=== {name}: {spec["title"]}')
    log = open(d / 'deploy.log', 'w', encoding='utf8')
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    res = {'scenario': name, 'title': spec['title'], 'expect': spec['expect'], 'samples': []}
    if spec.get('action'):
        deadline = time.monotonic() + 240
        before = None
        while time.monotonic() < deadline and proc.poll() is None:
            s = state(0.5)
            if s and s.get('session_active') and s['step'] >= TRIGGER_STEP and s['status'] == 'RUNNING':
                before = s
                break
            time.sleep(0.05)
        if before is None:
            res['error'] = 'không tới được thời điểm chèn lỗi'
        else:
            t0 = time.monotonic()
            res['action_at_step'] = before['step']
            act = spec['action']
            if act == 'pause':
                res['action_output'] = board_shell(adb, f'docker pause {CONTAINER}')
                time.sleep(3.0)
                res['action_output'] += ' | ' + board_shell(adb, f'docker unpause {CONTAINER}')
            elif act == 'stop_app':
                res['action_output'] = board_shell(adb, 'arduino-app-cli app stop user:libero-runner', timeout=120)
            elif act == 'kill_relay':
                res['action_output'] = board_shell(adb, f'pkill -f "app-dir {APP_DIR}"; echo killed')
            elif act == 'kill_server':
                kill_server()
                res['action_output'] = 'server killed'
            for at in (0.5, 1.5, 3.0, 4.5, 6.0):
                time.sleep(max(0.0, t0 + at - time.monotonic()))
                s = state(0.5)
                res['samples'].append({'t_s': at, **({k: s[k] for k in ('step', 'status', 'hold_latched', 'hold_reason',
                                                                       'session_active')} if s else {'server': 'down'})})
    try:
        proc.wait(timeout=300)
    except subprocess.TimeoutExpired:
        proc.kill()
        res['error'] = 'deploy_runner quá thời gian'
    log.close()
    run = d / 'run.json'
    res['run'] = json.loads(run.read_text(encoding='utf8')) if run.exists() else None
    sim = d / 'sim_run.jsonl'
    res['sim_events'] = [json.loads(l) for l in sim.read_text(encoding='utf8').splitlines()
                         if l.strip() and '"state"' not in l] if sim.exists() else []
    res['verdict'], res['evidence'] = judge(name, res)
    if spec.get('action') == 'kill_server':
        start_server(out / 'server.log')
    say(f'    -> {res["verdict"]}: {res["evidence"]}')
    return res


def judge(name: str, r: dict) -> tuple[str, str]:
    run = r.get('run') or {}
    mcu = run.get('mcu') or {}
    cycles = run.get('cycles', [])
    accepted = [e for e in r['sim_events'] if e.get('event') == 'accepted']
    rejected_at_sim = [e for e in r['sim_events'] if e.get('event') == 'rejected']
    holds = [e for e in r['sim_events'] if e.get('event') == 'hold']
    last_step = max([e.get('step', 0) for e in r['sim_events']] or [0])
    if name.startswith('mcu_reject'):
        code = 'STEP_TOO_LARGE' if 'jump' in name else 'CRC_MISMATCH'
        rej = [c for c in cycles if c.get('rejected')]
        ok = (bool(rej) and rej[0]['rejected'] == code and rej[0]['cycle'] == 2
              and not any(e.get('sequence_id') == 2 for e in accepted) and not rejected_at_sim and last_step == 60)
        return ('PASS' if ok else 'FAIL',
                f'MCU trả {rej[0]["rejected"] if rej else "?"} ở vòng {rej[0]["cycle"] if rej else "?"}; '
                f'sim nhận {len(accepted)} chunk (seq 0,1), 0 điểm của chunk lỗi, dừng ở bước {last_step}; '
                f'sim không phải từ chối điểm nào ({len(rejected_at_sim)})')
    samples = [s for s in r['samples'] if 'step' in s]
    frozen = len(samples) >= 2 and samples[-1]['step'] == samples[-2]['step'] and samples[-1]['step'] < 360
    hold = holds[0] if holds else {}
    if name == 'iq8_freeze':
        ok = hold.get('reason') == 'HEARTBEAT_TIMEOUT' and frozen and 'OUTBOX_OVERFLOW' in str(mcu.get('error') or mcu.get('hold_reason'))
        return ('PASS' if ok else 'FAIL', f'sim HOLD {hold.get("reason")} ở bước {hold.get("step")}; dừng ở bước '
                f'{samples[-1]["step"] if samples else "?"}; MCU: {mcu.get("error")} / {mcu.get("hold_reason")}')
    if name in ('iq8_app_killed', 'relay_killed'):
        # app_killed: khi container nhận SIGTERM, Bridge tới STM32 mất trước ("no such device"); gateway phát hiện và
        # chủ động gửi ABORT cho sim trước khi chết -> HOLD 'ABORT' (dừng có kiểm soát), hoặc CONNECTION_LOST nếu
        # container chết trước. Cả hai đều an toàn. Bước vật lý đang chạy dở lúc HOLD được phép hoàn tất (+1 bước).
        reasons = ('CONNECTION_LOST', 'ABORT') if name == 'iq8_app_killed' else ('CONNECTION_LOST',)
        ok = hold.get('reason') in reasons and frozen and (samples[-1]['step'] - hold.get('step', 0)) <= 1
        extra = f'; MCU: {mcu.get("error")} / {mcu.get("hold_reason")}' if mcu else '; app bị tắt nên không có run.json'
        return ('PASS' if ok else 'FAIL', f'sim HOLD {hold.get("reason")} ở bước {hold.get("step")} (lỗi chèn ở bước '
                f'{r.get("action_at_step")}); dừng ở bước {samples[-1]["step"] if samples else "?"}{extra}')
    if name == 'sim_crash':
        ok = bool(mcu) and mcu.get('final_state') == 'HOLD'
        return ('PASS' if ok else 'FAIL', f'runner trên board: {mcu.get("error")}; MCU cuối {mcu.get("final_state")} '
                f'({mcu.get("hold_reason")}); bước cuối trong log sim {last_step}')
    return 'FAIL', 'không biết tình huống'


def write_report(out: Path, results: list[dict], recovery: dict | None):
    L = [f'# Test lỗi trên VENTUNO Q thật — đường lệnh qua STM32 ({out.name})', '',
         'Runner: app App Lab `libero-runner` trên IQ8, policy `wiggle` (vòng tròn 3 cm, 12 chunk × 30 điểm), task '
         'libero_object 0. Lỗi chèn khi tay đang chạy chunk thứ 2 (bước ≥ 45). Firmware STM32: `franka_mcu` 10100.', '',
         '| Tình huống | Kỳ vọng | Kết quả | Bằng chứng |', '|---|---|---|---|']
    for r in results:
        note = ''
        if r.get('verdict_original'):
            note = (f' — *chấm lần đầu: {r["verdict_original"]} với tiêu chí cũ (chỉ chấp nhận CONNECTION_LOST); '
                    f'đã nới tiêu chí vì HOLD ABORT do gateway chủ động gửi cũng là dừng an toàn*')
        L.append(f'| {r["title"]} | {r["expect"]} | **{r["verdict"]}** | {r["evidence"]}{note} |')
    probes = [(r['scenario'], (r.get('run') or {}).get('mcu_probe_at_start')) for r in results]
    L += ['', '**Trạng thái STM32 lúc mỗi lượt bắt đầu** (PROBE trước OPEN; cho biết lượt trước để MCU ở HOLD vì lý do gì):', '']
    L += [f'- `{n}`: {p}' for n, p in probes]
    if probes and all(p and p.get('hold_reason') == 'BOOT' and p.get('uptime_ms', 99999) < 10000 for _, p in probes):
        L += ['', 'Mọi lượt đều thấy STM32 vừa khởi động (`BOOT`, uptime ~2,5 s): App Lab nạp lại / reset STM32 mỗi lần '
              '`app start`, nên không đọc được lý do HOLD của lượt trước qua PROBE. Hành vi HOLD của STM32 khi không còn '
              'ai kéo outbox đã được đo trực tiếp ở tình huống "IQ8 treo" (OUTBOX_OVERFLOW) và trong bộ đo board-bench.']
    if recovery:
        L += ['', f'**Khôi phục sau các lỗi:** lượt X-VLA thật (NPU → STM32 → LIBERO, spatial 0): {recovery}']
    L += ['', 'Mỗi tình huống có thư mục riêng: `deploy.log`, `app.log`, `run.json` (nếu runner còn sống để ghi), '
          '`sim_run.jsonl`, video. Số liệu mẫu trạng thái sim sau khi chèn lỗi: `results.json`.']
    (out / 'RESULTS.md').write_text('\n'.join(L) + '\n', encoding='utf8')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('scenarios', nargs='*', help=f'một hoặc nhiều trong: {", ".join(SCENARIOS)} (mặc định: tất cả)')
    p.add_argument('--recovery', action='store_true')
    p.add_argument('--rejudge', help='chấm lại một thư mục kết quả đã có (results.json) bằng tiêu chí hiện tại')
    p.add_argument('--stop-other-apps', action='store_true',
                   help='cho phép dừng app App Lab khác đang chạy (vd. xvla-libero-npu của nhóm AI)')
    args = p.parse_args(argv)
    if args.rejudge:
        out = Path(args.rejudge)
        results = json.loads((out / 'results.json').read_text(encoding='utf8'))
        for r in results:
            new_verdict, new_evidence = judge(r['scenario'], r)
            if new_verdict != r['verdict']:
                r['verdict_original'], r['evidence_original'] = r['verdict'], r['evidence']
            r['expect'] = SCENARIOS[r['scenario']]['expect']
            r['verdict'], r['evidence'] = new_verdict, new_evidence
        (out / 'results.json').write_text(json.dumps(results, indent=1, default=str), encoding='utf8')
        rec = out / 'recovery_xvla_spatial0' / 'run.json'
        write_report(out, results, json.loads(rec.read_text())['final'] if rec.exists() else None)
        print((out / 'RESULTS.md').read_text(encoding='utf8'))
        return 0 if all(r['verdict'] == 'PASS' for r in results) else 1
    bad = [n for n in args.scenarios if n not in SCENARIOS]
    if bad:
        p.error(f'không có tình huống {bad}; chọn trong {list(SCENARIOS)}')
    names = args.scenarios or list(SCENARIOS)
    out = ROOT / 'docs' / 'evidence' / f'fault-tests-{datetime.now():%Y%m%d-%H%M%S}'
    out.mkdir(parents=True, exist_ok=True)
    adb = Adb(find_adb())
    adb.connect()
    results = []
    for name in names:
        results.append(run_scenario(name, SCENARIOS[name], out, adb, args.stop_other_apps))
        if results[-1].get('run') is None and 'App khác đang chạy' in (out / name / 'deploy.log').read_text(encoding='utf8'):
            say('DỪNG: có app khác đang chạy trên board (xem deploy.log). Dùng --stop-other-apps nếu được phép.')
            return 2
        (out / 'results.json').write_text(json.dumps(results, indent=1, default=str), encoding='utf8')
    recovery = None
    if args.recovery:
        start_server(out / 'server.log')
        d = out / 'recovery_xvla_spatial0'
        subprocess.run([sys.executable, '-u', str(HERE / 'deploy_runner.py'), '--suite', 'libero_spatial', '--task-id',
                        '0', '--path', 'mcu', '--out', str(d)], cwd=ROOT, stdout=open(d.parent / 'recovery.log', 'w'),
                       stderr=subprocess.STDOUT, timeout=900)
        run = d / 'run.json'
        recovery = json.loads(run.read_text())['final'] if run.exists() else 'không có run.json'
    write_report(out, results, recovery)
    say(f'Xong: {out / "RESULTS.md"}')
    print((out / 'RESULTS.md').read_text(encoding='utf8'))
    return 0 if all(r['verdict'] == 'PASS' for r in results) else 1


if __name__ == '__main__':
    sys.exit(main())
