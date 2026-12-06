"""Ghi lại test rút cáp USB-C: mỗi 0,3 giây xem laptop còn thấy board, hai model, web và lượt chạy hiện tại.
Chỉ đọc. Chạy trên Windows: python unplug_recorder.py <adb.exe> <file .jsonl> [giây]. Dòng chỉ in khi có thay đổi."""
import json, subprocess, sys, threading, time, urllib.request
ADB, OUT, SEC = sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 900
now = {}


def get(url, t=1.0):
    try:
        return json.load(urllib.request.urlopen(url, timeout=t))
    except Exception:
        return None


def loop(fn, period):
    while True:
        try:
            now.update(fn())
        except Exception as e:
            now['probe_error'] = type(e).__name__
        time.sleep(period)


def usb():
    r = subprocess.run([ADB, '-d', 'get-state'], capture_output=True, text=True, timeout=10)
    return {'usb': r.stdout.strip() or 'mất'}


def xvla():
    s = get('http://127.0.0.1:8080/api/status')
    return {'xvla': 'ok' if s else 'mất', **({'stm32': 'ok' if s['stm32']['available'] else 'mất',
            'stm32_accepted': s['stm32']['chunks_accepted'], 'stm32_unchecked': s['stm32']['chunks_unchecked'],
            'app_started': s['started_at']} if s else {'stm32': '?'})}


def smol(): return {'smolvla': 'ok' if get('http://127.0.0.1:8767/api/status') else 'mất'}


def bridge():
    s = get('http://127.0.0.1:8002/api/health')
    return {'demo_bridge_thay_board': s['board']['reachable'] if s else None,
            'episode_running': s['episode_running'] if s else None}


def run():
    s = get('http://127.0.0.1:8001/api/v1/runs?limit=1')
    if not s: return {'web': 'mất'}
    r = s['runs'][0]
    return {'web': 'ok', 'run': r['run_id'], 'run_text': r['ui_text'], 'phase': r['phase'], 'outcome': r['outcome'],
            'reason': r['reason_code']}


for fn in (usb, xvla, smol, bridge, run):
    threading.Thread(target=loop, args=(fn, .3), daemon=True).start()
t0, last = time.time(), None
with open(OUT, 'w', encoding='utf8') as f:
    while time.time() - t0 < SEC:
        cur = dict(now)
        if cur != last:
            line = json.dumps({'t': time.strftime('%H:%M:%S') + f'.{int(time.time() * 10 % 10)}', **cur}, ensure_ascii=False)
            f.write(line + '\n'); f.flush()
            last = cur
        time.sleep(.1)
