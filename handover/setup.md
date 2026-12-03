# Setup

**Status: Verified on demo laptop (Windows 11 + WSL2 Ubuntu + Arduino VENTUNO Q over USB-C and LAN, 30 Nov 2026)**

> Scope note: This setup reproduces the live **simulation + VENTUNO Q Hexagon HTP v75 NPU** unified two-arm console (**SO-101** + **Franka Panda LIBERO**). Physical SO-101 arm wiring/calibration is scheduled for Semester 2.

## Equipment and access

- **Edge AI board:** Arduino **VENTUNO Q** (Qualcomm Hexagon HTP v75 NPU, Linux `aarch64`) connected to the host laptop via **USB-C** (recommended — ADB forwarding requires zero Wi-Fi/firewall rules) or lab LAN.
- **Host laptop:** Windows 11 with **WSL2 Ubuntu**, **Node.js 20+** on Windows (for building the React/Three.js frontend), and **Arduino App Lab** (bundles `adb.exe`).
- **Browser client:** Chrome or Edge on the host laptop (`http://localhost:8001`), or an iPad/laptop on the same LAN via Windows `netsh interface portproxy` (see [`robo-arm-app-main/docs/run-on-one-machine.md`](../robo-arm-app-main/docs/run-on-one-machine.md)).

## Software and versions

| Component | Location / Environment | Key Packages / Artifacts |
| --- | --- | --- |
| **Web console frontend** | Windows clone `C:\Robo-Arm-COS40005\robo-arm-app-main` | Node 20+, React 18, TypeScript, Vite, Three.js (`dist/` served by backend) |
| **Unified web backend (`:8001`)** | WSL venv `~/.venvs/robo-be` | FastAPI, Uvicorn, SQLite WAL (clone on WSL ext4 `~/Robo-Arm-COS40005`, NOT `/mnt/c`) |
| **SO-101 MuJoCo sim (`:8000`)** | WSL venv `~/.venvs/so101sim` | `mujoco`, `numpy`, `Pillow` (`so101sim/requirements.txt`), EGL via `GALLIUM_DRIVER=d3d12` |
| **Franka Panda LIBERO bridge (`:8002`)** | WSL venv `~/libero` | LeRobot 0.6.1 + LIBERO, `fastapi==0.165.0`, `uvicorn[standard]==0.54.0` |
| **VENTUNO Q — VLA NPU app: X-VLA (`:8766` / `:8080`) + SmolVLA (`:8767`)** | Arduino App Lab `user:vla-npu-dual` (boot app), source [`app_lab/vla-npu-dual`](../app_lab/vla-npu-dual/README.md) | ORT 1.32.0 + onnxruntime-qnn 2.8.0 plugin (QNN 2.52.0, HTP v75); X-VLA models (913 MB) hard-linked from `user:xvla-libero-npu`, SmolVLA models (~442 MB) hard-linked from `/home/arduino/smolvla_so101_models/` |
| **VENTUNO Q — fallback** | `user:xvla-libero-npu` + board venv `/home/arduino/onnx-qnn-experiment/venv` | Previous two-process setup: X-VLA App Lab package, and `so101_board/` scripts in `/home/arduino/smolvla_so101/` on `onnxruntime-qnn` 1.23.0 |

## Installation and first run

1. **Clone inside WSL ext4** (SQLite WAL requires a native Linux filesystem):

   ```bash
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git ~/Robo-Arm-COS40005
   ```

2. **Create Python virtual environments in WSL:**

   ```bash
   # Web backend (:8001)
   python3 -m venv ~/.venvs/robo-be
   ~/.venvs/robo-be/bin/pip install -r ~/Robo-Arm-COS40005/robo-arm-app-main/backend/requirements.txt

   # SO-101 MuJoCo simulator (:8000)
   python3 -m venv ~/.venvs/so101sim
   ~/.venvs/so101sim/bin/pip install -r ~/Robo-Arm-COS40005/so101sim/requirements.txt

   # LIBERO bridge (:8002) — after installing LeRobot 0.6.1 + LIBERO into ~/libero:
   ~/libero/bin/pip install fastapi==0.165.0 "uvicorn[standard]==0.54.0"
   ```

3. **Build the frontend on Windows** (Node 20+):

   ```powershell
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git C:\Robo-Arm-COS40005
   cd C:\Robo-Arm-COS40005\robo-arm-app-main
   npm ci
   npm run build
   ```

4. **Verify board artifacts on VENTUNO Q (via ADB over USB-C):**
   - App Lab app `user:vla-npu-dual` installed and set as the default app (install steps in [`app_lab/vla-npu-dual`](../app_lab/vla-npu-dual/README.md)); `user:xvla-libero-npu` kept as fallback.
   - `so101_board/{smolvla_server.py,smolvla_runner.py,smolvla_config.json}` copied to `/home/arduino/smolvla_so101/` (fallback setup only).
   - Compiled QNN context caches present in `/home/arduino/smolvla_so101_models/smolvla_prefix_npu/` (rebuild instructions in [`so101_board/README.md`](../so101_board/README.md)).

## Validation

Run automated test suites before a demo:

```bash
# Backend (WSL ext4 — 181 passed, 1 skipped on 30 Nov 2026)
cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend && ~/.venvs/robo-be/bin/pytest

# Board server + USB-C HTTP/TCP tunnel (11 passed on 30 Nov 2026)
cd ~/Robo-Arm-COS40005 && python3 -m pytest so101_board/tests

# LIBERO bridge (61 passed)
cd ~/Robo-Arm-COS40005 && ~/libero/bin/python -B -m pytest demo_bridge/tests -q -p no:cacheprovider
```

```powershell
# Frontend (Windows — 83 passed across 13 files + clean tsc/vite build on 30 Nov 2026)
cd C:\Robo-Arm-COS40005\robo-arm-app-main
npm test -- --run
npm run build
```

For live end-to-end startup and smoke checks, proceed to [Deployment](deployment.md).

## Owner and support

- **Integration & deployment handover owner:** Hoan (`henryhoang207`)
- **Component contacts:** AI (Duc, Hoan) · SoftDev (Khanh, Trieu) · IoT (Chung)
