# Deployment

**Status: Verified end-to-end on Arduino VENTUNO Q Hexagon HTP v75 + WSL2 simulators + Chromium web console (30 Nov 2026)**

## Configuration

The backend (`robo-arm-app-main/backend/`, port `8001`) supports five `.env` presets. For full dual-arm demos over a single USB-C cable, use **`multi-arm.env.example`**:

| Preset | Purpose | Required Simulators & Board Servers |
| --- | --- | --- |
| **`multi-arm.env.example`** *(recommended)* | Live **SO-101 ↔ Franka Panda** header toggle in one UI | `so101sim :8000`, `demo_bridge :8002`, VENTUNO Q `user:vla-npu-dual` (SmolVLA `:8767` + X-VLA `:8766/:8080`), `usb_tunnel.py --all` |
| `so101-board.env.example` | SO-101 MuJoCo + SmolVLA All-NPU only | `so101sim :8000`, VENTUNO Q `user:vla-npu-dual` (`:8767`), `usb_tunnel.py --port 8767` |
| `libero.env.example` | Franka Panda LIBERO + X-VLA All-NPU only | `demo_bridge :8002`, VENTUNO Q `user:vla-npu-dual` (`:8766/:8080`) (LAN or USB-C) |
| `SO101_SIM_LINK=real SO101_BOARD_LINK=reference` | SO-101 MuJoCo + scripted reference controller (no board) | `so101sim :8000` |
| `.env.example` | Mock sim + mock board inside backend (UI dev) | Backend `:8001` only |

```text
Browser (:8001) ──WS/REST──▶ Unified Backend (ArmManager, :8001)
                               ├── SO-101 ───────▶ so101sim (:8000) + USB-C HTTP :8767 ──▶ SmolVLA All-NPU (VENTUNO Q)
                               └── Franka Panda ─▶ demo_bridge (:8002) + USB-C TCP :8766 / HTTP :8080 ──▶ X-VLA All-NPU (VENTUNO Q)
```

## Start and connect (Unified Multi-Arm over Pure USB-C)

Start components in order:

1. **VENTUNO Q board — both all-NPU servers in one App Lab app:**
   - **VLA NPU (X-VLA + SmolVLA)** (`user:vla-npu-dual`, source in [`app_lab/vla-npu-dual`](../app_lab/vla-npu-dual/README.md)) is the board's boot app and serves X-VLA (`:8766/:8080`) and SmolVLA (`:8767`). Check it, and start it only if it is not running:

     ```powershell
     adb shell "arduino-app-cli app ps"
     adb shell "arduino-app-cli app start user:vla-npu-dual"
     ```

   - Fallback (previous setup): stop `user:vla-npu-dual`, start `user:xvla-libero-npu`, and run `smolvla_server.py` from the board venv as in [`so101_board/README.md`](../so101_board/README.md).

2. **WSL terminal 1 — Pure USB-C multi-port tunnel (`:8767`, `:8080`, `:8766`):**

   ```bash
   cd ~/Robo-Arm-COS40005
   python3 so101_board/usb_tunnel.py --all
   ```

   > Why needed: under WSL2 NAT, Windows `adb.exe forward` binds Windows `127.0.0.1` only. `usb_tunnel.py --all` sets up `adb forward` and relays HTTP (`:8767`, `:8080`) via pooled stdio workers and raw binary TCP (`:8766`) via `O_BINARY` socket pumps with zero firewall rules.

3. **WSL terminal 2 — SO-101 MuJoCo simulator (`:8000`):**

   ```bash
   cd ~/Robo-Arm-COS40005/so101sim/board_server
   MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/.venvs/so101sim/bin/python app.py --mode local --no-viewer
   ```

4. **WSL terminal 3 — LIBERO Franka Panda bridge (`:8002`):**

   ```bash
   cd ~/Robo-Arm-COS40005
   MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/libero/bin/python -m demo_bridge.app --board-host 127.0.0.1
   ```

   Wait ~1 min until the log prints `scene libero_goal/8 ready`.

5. **WSL terminal 4 — Unified web backend (`:8001`):**

   ```bash
   cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend
   cp multi-arm.env.example .env
   echo "SO101_FE_DIST_DIR=/mnt/c/Robo-Arm-COS40005/robo-arm-app-main/dist" >> .env
   ~/.venvs/robo-be/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 3
   ```

6. **Open `http://localhost:8001`** in Chrome or Edge.

## Check operation

1. **Board endpoints from WSL:**
   - `curl http://127.0.0.1:8767/api/status` → `"ok": true`, `"all_on_npu": true`, `"prefix_provider": "QNNExecutionProvider"`, `"core_provider": "QNNExecutionProvider"`.
   - `curl http://127.0.0.1:8080/api/status` → `"mode": "full-onboard-stage1+stage2"`, `"all_on_npu": true`.
2. **Backend arm registry:** `curl http://127.0.0.1:8001/api/v1/arms` → both `"so101"` and `"panda"` show `"sim_online": true`, `"board_online": true`.
3. **SO-101 live run:** Select **SO-101** in the header, choose **SmolVLA (SO-101) · W8A16**, press **Send command** → `Pipeline` shows `AI ~503 ms`, SO-101 3D URDF & Command ghost track smoothly (`Tracking Good ~0.1°`), and the **Franka Panda** switch button stays disabled while moving.
4. **Franka Panda live run:** Press **STOP** then **Ready** on SO-101, click **Franka Panda** in the header (switches in-place with zero reload), pick **`put the bowl on the stove`**, press **Send command** → 3D Panda + dashed blue planned EEF path animate live and complete with **`Done`** (~33 s).

## Stop, reset and recover

- **Emergency / normal halt in UI:** Press **STOP** (first button in the header, never disabled, zero confirmation).
  - On SO-101, backend sends `POST /api/abort` to `so101sim` and cancels the `BoardLink` inference loop, confirming `Stopped` only after reading `USER_ABORT` HOLD from `/api/state`.
  - On Franka Panda, backend calls `POST /api/episodes/{id}/stop` on `demo_bridge`.
- **Resume:** After any `STOP` or board disconnect, the backend never auto-resumes. Press **Ready** before sending the next command.
- **USB-C reconnect recovery:** If the USB-C cable briefly drops, ADB forwards are cleared; re-run `usb_tunnel.py --all` (or re-issue `adb forward` for ports `8767`, `8080`, `8766`). The backend recovers automatically and requests **Ready**.
- **Shutdown:** `Ctrl+C` in each WSL terminal (backend uses `--timeout-graceful-shutdown 3`). Board servers may remain running.

## Versions and evidence

- **Unified multi-arm UI & USB-C tunnel:** merged on `main` (`683b56e`, `feat/unified-arm-switcher`)
- **All-NPU SmolVLA Stage 1 prefix:** merged on `main` (`0dc911d`, `feat/smolvla-prefix-npu`), detailed in [`docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md`](../docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md)
- **X-VLA LIBERO 14-prompt recording (10/10 Goal):** [`demo_bridge/recordings/2026-11-26/README.md`](../demo_bridge/recordings/2026-11-26/README.md)
- **Product & research evidence tables:** [`evidence/product/README.md`](../evidence/product/README.md), [`evidence/research/README.md`](../evidence/research/README.md)
