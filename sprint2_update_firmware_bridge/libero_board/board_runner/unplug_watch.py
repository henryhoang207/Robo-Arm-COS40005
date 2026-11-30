#!/usr/bin/env python3
"""Ghi trạng thái simulation mỗi 100 ms trong bài test rút cáp USB-C (chạy trên laptop, song song với deploy_runner).

Ghi lại: lúc board nối vào, bước cuối trước khi mất kết nối, lúc sim HOLD và lý do, và trong 30 s sau đó số bước có
tăng thêm không (kể cả khi cắm cáp lại). Kết quả: <out>/unplug_watch.json.
"""
import json
from pathlib import Path
import sys
import time
import urllib.request


def state():
    try:
        with urllib.request.urlopen('http://127.0.0.1:8000/api/state', timeout=0.5) as r:
            return json.load(r)
    except Exception:  # noqa: BLE001
        return None


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    rec = {'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'samples': []}
    t0 = time.monotonic()
    connected_at = hold_at = None
    last_running = None
    while time.monotonic() - t0 < 900:
        s = state()
        now = round(time.monotonic() - t0, 2)
        if s:
            keep = {k: s[k] for k in ('step', 'status', 'hold_latched', 'hold_reason', 'session_active', 'run_id')}
            keep['t'] = now
            if connected_at is None and s['session_active'] and s['status'] == 'RUNNING':
                connected_at = now
                rec['run_id'] = s['run_id']
            if s['status'] == 'RUNNING' and not s['hold_latched']:
                last_running = keep
            if connected_at is not None and hold_at is None and s['hold_latched'] and s['run_id'] == rec.get('run_id'):
                hold_at = now
                rec['hold'] = keep
                rec['last_running_before_hold'] = last_running
                print(f'HOLD {s["hold_reason"]} at step {s["step"]} (last running step {last_running and last_running["step"]})',
                      flush=True)
            if hold_at is None or len(rec['samples']) % 10 == 0 or now - hold_at < 3:
                rec['samples'].append(keep)
        if hold_at is not None and now - hold_at > 30:
            after = [x for x in rec['samples'] if x['t'] >= hold_at]
            rec['steps_after_hold'] = (max(x['step'] for x in after) - rec['hold']['step']) if after else None
            rec['reconnected_after_hold'] = any(x['session_active'] for x in after if x['t'] > hold_at + 1)
            break
        time.sleep(0.1)
    rec['connected_at_s'], rec['hold_at_s'] = connected_at, hold_at
    (out / 'unplug_watch.json').write_text(json.dumps(rec, indent=1), encoding='utf8')
    print(f'WATCH_DONE hold={rec.get("hold")} steps_after_hold={rec.get("steps_after_hold")} '
          f'reconnected={rec.get("reconnected_after_hold")}', flush=True)


main()
