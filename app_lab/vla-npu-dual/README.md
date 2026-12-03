# VLA NPU (X-VLA + SmolVLA) — Arduino App Lab app

One Arduino App Lab app (`user:vla-npu-dual`) that serves **both** all-NPU policies on the
VENTUNO Q Hexagon HTP v75, so both appear in App Lab's log and start and stop with one button.
It is the board's default (boot) app.

| Policy | Arm | Ports | Runs as |
| --- | --- | --- | --- |
| X-VLA LIBERO W8A16 | Franka Panda | TCP `8766`, HTTP `8080` | main process; `python/xvla_main.py` is the `user:xvla-libero-npu` App Lab package's `main.py`, unchanged |
| SmolVLA SO-101 W8A16 (Milestone B 4-cube) | SO-101 | HTTP `8767` | supervised child process (`python/smolvla_server.py`) |

App Lab runs only one app at a time (`arduino-app-cli` refuses to start an app while another is
running), so SmolVLA cannot run as a second app next to `user:xvla-libero-npu`; both share this one.

## How it starts

1. `python/main.py` starts X-VLA exactly as `user:xvla-libero-npu` did.
2. Once X-VLA answers on `:8080`, a supervisor thread launches `smolvla_server.py` on `:8767`
   and relays its output into the App Lab log. A SmolVLA crash is logged and retried with backoff
   (5 s, doubling to 60 s); it never stops X-VLA.

Log lines:

- `[xvla-app] chunk #N: total=…ms (…)` per X-VLA chunk
- `[smolvla-app] chunk #N: total=…ms (pre=…, prefix=…, core10=…, post=…) task='…'` per SmolVLA chunk
- `[smolvla-supervisor] …` when SmolVLA starts, exits or restarts

## Files

| File | Source |
| --- | --- |
| `app.yaml` | App Lab manifest: name, ports `8766`, `8080`, `8767` |
| `python/main.py` | Entry point: X-VLA in-process + SmolVLA supervisor |
| `python/xvla_main.py` | X-VLA App Lab package `main.py`, unchanged |
| `python/smolvla_server.py`, `smolvla_runner.py`, `smolvla_config.json` | [`so101_board/`](../../so101_board/README.md) at `a4082eb` (Milestone B) with the changes below. Keep them in sync when `so101_board/` changes |
| `python/requirements.txt` | Same as the X-VLA package: `onnxruntime-qnn`, `numpy`, `tokenizers`, `pillow` |

Changes from `so101_board/`:

- QNN sessions use the container's **onnxruntime 1.32 + onnxruntime-qnn 2.8 plugin EP**
  (`register_execution_provider_library` + `add_provider_for_devices`), as X-VLA does. The
  old `providers=[("QNNExecutionProvider", …)]` path stays as the fallback when `onnxruntime_qnn`
  is not installed (board venv, laptop).
- The HTP backend is the one bundled with `onnxruntime_qnn` (QNN 2.52), not `/usr/lib/libQnnHtp.so`.
- One `[smolvla-app] chunk #N` log line per chunk (and per error) instead of HTTP access lines.

The 13 tests in `so101_board/tests/test_smolvla_server.py` pass against these copies.

Models are not in this repo (see [`data/README.md`](../../data/README.md)).

## Verified on the board (3 Dec 2026)

- The Milestone B SmolVLA QNN context binaries (built under the board-venv ORT 1.23 stack) load
  unchanged under the container's ORT 1.32 / QNN 2.52: `all_on_npu: true`, ready in 1.2 s, no recompile.
- SO-101 from the web console, one run per colour (red, green, blue, yellow): **4/4 success**,
  68 chunks, steady **~490–545 ms/chunk** (prefix ~210 ms, core10 ~250 ms; occasional slow chunks
  up to ~660 ms). In line with the Milestone B baseline (~505–555 ms end to end); no regression.
- The 45-chunk QNN worker recycle fired in the container (chunk #46 normal, run succeeded).
- Killing `smolvla_server.py` (plain `pkill`) → the supervisor relaunched it in ~6 s; X-VLA stayed up.
- Franka Panda "put the bowl on the plate": **1/1 success**, 3 X-VLA chunks at 358–431 ms, as before.
- This is a smoke check per arm, not a full Milestone B re-validation.

## Install on a board

Needs `user:xvla-libero-npu` (X-VLA models and venv) and `/home/arduino/smolvla_so101_models/`
(SmolVLA models) already on the board. From a Windows checkout of this repo:

```powershell
$adb = "C:\Users\hoanh\AppData\Local\Arduino15\packages\arduino\tools\adb\32.0.0\adb.exe"
& $adb shell "mkdir -p /home/arduino/ArduinoApps/vla-npu-dual"
& $adb push app_lab\vla-npu-dual\app.yaml app_lab\vla-npu-dual\README.md app_lab\vla-npu-dual\python /home/arduino/ArduinoApps/vla-npu-dual/
```

Then on the board (`adb shell`):

```bash
A=/home/arduino/ArduinoApps/vla-npu-dual
mkdir -p $A/models/smolvla $A/.cache
# Hard links: no extra disk. Never overwrite these files in place; they are shared with the source folders.
cp -al /home/arduino/ArduinoApps/xvla-libero-npu/models/. $A/models/
cp -al /home/arduino/smolvla_so101_models/. $A/models/smolvla/
# Seed the venv from the X-VLA app so the first start needs no internet (same requirements.txt).
cp -a /home/arduino/ArduinoApps/xvla-libero-npu/.cache/.venv /home/arduino/ArduinoApps/xvla-libero-npu/.cache/uv \
      /home/arduino/ArduinoApps/xvla-libero-npu/.cache/installed_requirements.txt $A/.cache/
arduino-app-cli app stop user:xvla-libero-npu        # one app at a time
pkill -f smolvla_so101/smolvla_server.py             # frees :8767 if the board-venv server runs
arduino-app-cli app start user:vla-npu-dual
arduino-app-cli properties set default user:vla-npu-dual   # start on boot
```

Without the venv seed, App Lab installs `requirements.txt` on first start (needs internet; not tested).

## Run, stop, logs

```bash
arduino-app-cli app ps
arduino-app-cli app start user:vla-npu-dual
arduino-app-cli app logs user:vla-npu-dual
arduino-app-cli app stop user:vla-npu-dual
arduino-app-cli properties get default        # boot app; unset with: properties set default none
```

The web console needs no change: the USB-C tunnel (`so101_board/usb_tunnel.py --all`) forwards the same ports.

## Roll back to the two-process setup

```bash
arduino-app-cli app stop user:vla-npu-dual
arduino-app-cli app start user:xvla-libero-npu
nohup /home/arduino/onnx-qnn-experiment/venv/bin/python /home/arduino/smolvla_so101/smolvla_server.py \
  --model-root /home/arduino/smolvla_so101_models --port 8767 >/tmp/smolvla_server.log 2>&1 < /dev/null &
```

## Board caution

Do not run `docker exec`, `docker run` or `docker top` by hand on the VENTUNO Q. On 3 Dec 2026 a
manual `docker exec` into the X-VLA container hung in `runc init` and the board then wedged
(PID 1 in D state, load 38) until a power cycle. Use `arduino-app-cli` only.
