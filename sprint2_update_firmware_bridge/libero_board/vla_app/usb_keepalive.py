"""Keeps the laptop <-> VENTUNO Q USB-C link: after the cable is replugged, re-creates the adb port forwards.

Run on WINDOWS, next to the team's so101_board/usb_tunnel.py:  python usb_keepalive.py
Why: usb_tunnel.py calls `adb forward` only once at start; unplugging makes adb drop the forwards and nothing re-creates them,
so the web loses the board until the tunnel is restarted (seen in the unplug test on 3 Dec 2026).
"""
import glob
import os
import subprocess
import sys
import time

PORTS = (8767, 8766, 8080)      # SmolVLA, X-VLA TCP, X-VLA status + STM32
ADB = sorted(glob.glob(os.path.expandvars(
    r'%LOCALAPPDATA%\AppLab\*\data\packages\arduino\tools\adb\*\adb.exe')))


def adb(*args):
    r = subprocess.run([ADB[-1], *args], capture_output=True, text=True, timeout=15)
    return r.returncode, r.stdout.strip()


def log(msg):
    print(time.strftime('%H:%M:%S'), msg, flush=True)


def main():
    if not ADB:
        sys.exit('adb from Arduino App Lab not found')
    up = None
    while True:
        try:
            ok = adb('-d', 'get-state') == (0, 'device')
            if ok != up:
                log('board connected over USB-C' if ok else 'USB-C LOST, waiting for the cable')
                up = ok
            if ok:
                have = adb('forward', '--list')[1]
                for p in PORTS:
                    if f'tcp:{p} tcp:{p}' not in have:
                        code, _ = adb('-d', 'forward', f'tcp:{p}', f'tcp:{p}')
                        log(f'port forward {p} re-created: {"OK" if code == 0 else "error, will retry"}')
        except (subprocess.TimeoutExpired, OSError) as exc:
            log(f'adb is not answering: {exc}')
        time.sleep(1)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
