#!/usr/bin/env python3
"""Arduino App Lab entrypoint: X-VLA LIBERO (Franka Panda) + SmolVLA SO-101 on one VENTUNO Q.

App Lab runs one app at a time, so this app hosts both all-NPU policies in one container:

  - X-VLA LIBERO W8A16 : TCP :8766 + HTTP :8080. Same code as user:xvla-libero-npu (xvla_main.py,
                         unchanged), running in this process exactly as before.
  - SmolVLA SO-101 W8A16: HTTP :8767 (smolvla_server.py) in a supervised child process. It starts once
                         X-VLA answers on :8080, and its log lines appear in App Lab prefixed [smolvla...].

A SmolVLA failure is logged and retried with backoff; it never stops X-VLA.
"""
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

# Snapshot the environment before xvla_main pins BLAS/OpenMP to one thread: the SmolVLA server ran
# without that pin on the host, so its child process keeps the original environment.
_BASE_ENV = dict(os.environ)

import xvla_main  # noqa: E402  (registers the QNN plugin EP and sets X-VLA's thread pins on import)

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
SMOLVLA_MODELS = APP_DIR / "models" / "smolvla"
SMOLVLA_PORT = 8767
XVLA_STATUS_URL = "http://127.0.0.1:8080/api/status"


def _log(msg: str) -> None:
    print(f"[smolvla-supervisor] {msg}", flush=True)


def _wait_for_xvla(timeout_s: float = 180.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(XVLA_STATUS_URL, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


def _smolvla_cmd() -> list:
    return [
        sys.executable, "-u", str(HERE / "smolvla_server.py"),
        "--host", "0.0.0.0",
        "--port", str(SMOLVLA_PORT),
        "--prefix-dir", str(SMOLVLA_MODELS / "smolvla_prefix"),
        "--prefix-npu-dir", str(SMOLVLA_MODELS / "smolvla_prefix_npu"),
        "--core-dir", str(SMOLVLA_MODELS / "smolvla_w8a16"),
        "--config", str(HERE / "smolvla_config.json"),
        "--recycle-every", "45",
    ]


def _relay(proc: subprocess.Popen) -> None:
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        print(line if line.startswith("[smolvla") else f"[smolvla] {line}", flush=True)


def _supervise_smolvla() -> None:
    if _wait_for_xvla():
        _log("X-VLA is up on :8080; starting SmolVLA on :8767")
    else:
        _log("X-VLA did not answer on :8080 within 180 s; starting SmolVLA anyway")
    env = dict(_BASE_ENV)
    env["PYTHONUNBUFFERED"] = "1"
    backoff = 5.0
    while True:
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                _smolvla_cmd(), cwd=str(HERE), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
            )
        except Exception as exc:  # noqa: BLE001
            _log(f"could not launch SmolVLA: {type(exc).__name__}: {exc}")
        else:
            _relay(proc)
            code = proc.wait()
            _log(f"SmolVLA server exited with code {code}")
        # A run that stayed up for 10+ minutes resets the backoff; quick crashes back off up to 60 s.
        backoff = 5.0 if time.monotonic() - started > 600 else min(backoff * 2.0, 60.0)
        _log(f"restarting SmolVLA in {backoff:.0f} s")
        time.sleep(backoff)


def _attach_stm32() -> None:
    """X-VLA chunks are checked by the STM32 firmware (sketch/) before they leave the board; see stm32_link/."""
    try:
        from stm32_link import gate
        gate.attach(xvla_main)
    except Exception as exc:  # noqa: BLE001  (never stops the two policies)
        print(f"[stm32] not attached: {type(exc).__name__}: {exc}", flush=True)


def main() -> None:
    threading.Thread(target=_supervise_smolvla, name="smolvla-supervisor", daemon=True).start()
    _attach_stm32()
    xvla_main.main()


if __name__ == "__main__":
    main()
