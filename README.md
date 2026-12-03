# Robo-Arm_sedoitensau

AI robotics project for COS40005: investigate running a trained robot model on VENTUNO Q, first with simulation and later with a physical SO-101.

**GitHub is the technical source of truth.** Code, tests, research execution, evidence indexes and handover live here. Google Drive holds the formal reports and official AI Usage Log; the uploaded report copies are filed below for repository access.

Repository structure: **SCAF GitHub Repository Template v1.1**, adapted for this project.

## Current project direction

- **Duration:** eight months across two semesters; actual teaching dates remain to be agreed.
- **Semester 1 (demonstrated in simulation + VENTUNO Q NPU):** both **X-VLA (LIBERO, W8A16)** on Franka Panda and **SmolVLA (SO-101 Milestone B 4-cube, W8A16)** run end-to-end on the VENTUNO Q Hexagon HTP v75 NPU (`0` CPU fallback), connected over USB-C (or LAN) to their MuJoCo/LIBERO simulators and controlled from a single unified web console (`http://localhost:8001`) with live **SO-101 ↔ Franka Panda** arm switching and real-time 3D viewers.
- **Semester 2:** integrate, calibrate, and evaluate the physical SO-101 arm when hardware is available.
- **Team boundary:** AI owns the model and vision; IoT owns embedded control; SoftDev owns the web/mobile interface and app-side AI/IoT integration.
- **Remaining open items:** physical SO-101 embodiment calibration, sim-to-real fine-tuning on physical hardware, and formal multi-trial acceptance scoring.

Simulation and board NPU demonstrations do not establish physical-arm task success.

## Run the web demo (SO-101 + Franka Panda on VENTUNO Q NPU)

One web console (`http://localhost:8001`) drives **both** simulated arms live using **100% onboard VENTUNO Q Hexagon HTP v75 NPU** inference over **USB-C** (or Wi-Fi/LAN) — zero AI inference runs on the laptop:

- **SO-101 (4-cube LIBERO-style MuJoCo):** **SmolVLA W8A16** (`smolvla_4cube_v5_firm_expert/001000`, **95.0%** unseen 4-color closed-loop eval, **5/5** real-silicon VENTUNO Q grasps, `387.6 ms` NPU / `~505–555 ms` E2E, `0` CPU fallback).
- **Franka Panda (LIBERO Goal):** **X-VLA W8A16** (`full-onboard-stage1+stage2`, **10/10** verified LIBERO Goal prompts, `~407–424 ms` E2E) with live 3D Panda URDF and planned end-effector trajectory.

```text
Browser (:8001)
   │
   ▼
Unified Web Backend (robo-arm-app-main, :8001)  [live SO-101 ↔ Franka Panda switcher]
   ├──▶ SO-101 MuJoCo (so101sim, :8000)      ──▶ VENTUNO Q NPU (:8767)       SmolVLA W8A16 (4-cube)
   └──▶ LIBERO Bridge (demo_bridge, :8002)   ──▶ VENTUNO Q NPU (:8766/:8080) X-VLA W8A16 (Franka Panda)
                                                    ▲
                                        USB-C (usb_tunnel.py --all) or Wi-Fi/LAN

VENTUNO Q: one Arduino App Lab app, user:vla-npu-dual "VLA NPU (X-VLA + SmolVLA)",
serves both policies (:8766/:8080 + :8767) and starts on boot.
```

Details: [`so101_board/README.md`](so101_board/README.md) (All-NPU SmolVLA server, HTP compiler & USB-C tunnel), [`demo_bridge/README.md`](demo_bridge/README.md) (LIBERO bridge & goal scoring), and [`robo-arm-app-main/backend/README.md`](robo-arm-app-main/backend/README.md) (backend modes).

### One-time setup (demo laptop: Windows with WSL2 Ubuntu)

1. **VENTUNO Q board.**
   - **VLA NPU (X-VLA + SmolVLA)** (`user:vla-npu-dual`) is installed in Arduino App Lab on the board and set as its default (boot) app. It runs both all-NPU policies in one container: X-VLA LIBERO W8A16 on `:8766` (TCP) / `:8080` (HTTP) and SmolVLA SO-101 W8A16 on `:8767` (HTTP), and its App Lab log shows one `[xvla-app]` / `[smolvla-app] chunk #N` line per chunk. App Lab runs only one app at a time, which is why both policies share one app.
   - The app, its models (X-VLA `913 MB`; SmolVLA Milestone B QNN HTP context binaries, hard-linked from `/home/arduino/smolvla_so101_models/`) and the previous setup (`user:xvla-libero-npu` plus `/home/arduino/smolvla_so101/smolvla_server.py`, kept as a fallback) are on the board. The app's source and install steps are in [`app_lab/vla-npu-dual`](app_lab/vla-npu-dual/README.md); the models stay outside this repo.
2. **Clone this repo inside WSL** on the Linux filesystem (not `/mnt/c`, because SQLite WAL needs native Linux locks):

   ```bash
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git ~/Robo-Arm-COS40005
   ```

3. **Python environments inside WSL:**
   - **SO-101 simulator (`~/.venvs/so101sim`):**
     ```bash
     python3 -m venv ~/.venvs/so101sim
     ~/.venvs/so101sim/bin/pip install -r ~/Robo-Arm-COS40005/so101sim/requirements.txt
     ```
   - **LIBERO bridge (`~/libero`):** LeRobot 0.6.1 with LIBERO, plus FastAPI/Uvicorn:
     ```bash
     ~/libero/bin/pip install fastapi==0.165.0 "uvicorn[standard]==0.54.0"
     ```
   - **Web backend (`~/.venvs/robo-be`):**
     ```bash
     python3 -m venv ~/.venvs/robo-be
     ~/.venvs/robo-be/bin/pip install -r ~/Robo-Arm-COS40005/robo-arm-app-main/backend/requirements.txt
     ```

4. **Build the web frontend on Windows** (Node 20+; rebuild only when frontend code changes):

   ```powershell
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git C:\Robo-Arm-COS40005
   cd C:\Robo-Arm-COS40005\robo-arm-app-main
   npm ci
   npm run build
   ```

### Every demo (USB-C, recommended)

1. **PowerShell — Check the NPU app on the VENTUNO Q** (plug board in via USB-C). `user:vla-npu-dual` starts on boot and serves both arms; start it only if it is not running:

   ```powershell
   $adb = "C:\Users\hoanh\AppData\Local\Arduino15\packages\arduino\tools\adb\32.0.0\adb.exe"

   & $adb shell "arduino-app-cli app ps"                          # expect: user:vla-npu-dual running
   & $adb shell "arduino-app-cli app start user:vla-npu-dual"     # only if it is not running
   ```

   X-VLA is ready within a few seconds; SmolVLA starts right after it (about 1–2 s). Watch both in the Arduino App Lab app (**VLA NPU (X-VLA + SmolVLA)** → log) or with `& $adb shell "arduino-app-cli app logs user:vla-npu-dual"`.

2. **WSL Terminal 1 — USB-C tunnel** (forwards `:8767`, `:8080`, `:8766` into WSL `127.0.0.1` with zero Wi-Fi or Windows Firewall rules):

   ```bash
   cd ~/Robo-Arm-COS40005
   python3 so101_board/usb_tunnel.py --all
   ```

   Quick readiness check from any WSL shell:

   ```bash
   curl -s http://127.0.0.1:8767/api/status   # expects "all_on_npu": true
   curl -s http://127.0.0.1:8080/api/status   # expects "mode": "full-onboard-stage1+stage2"
   ```

3. **WSL Terminal 2 — SO-101 MuJoCo simulator (`:8000`):**

   ```bash
   cd ~/Robo-Arm-COS40005/so101sim/board_server
   MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/.venvs/so101sim/bin/python app.py --mode local --no-viewer --camera-fps 2
   ```

   *(Hardware `d3d12` at `--camera-fps 2` renders both cameras in ~560 ms with low CPU overhead and leaves cores free for LIBERO.)*

4. **WSL Terminal 3 — Franka Panda LIBERO bridge (`:8002`)** *(skip if testing SO-101 only)*:

   ```bash
   cd ~/Robo-Arm-COS40005
   MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/libero/bin/python -m demo_bridge.app --board-host 127.0.0.1
   ```

   Wait until the log prints **`scene libero_goal/8 ready`** (~1–2 min on startup).

5. **WSL Terminal 4 — Unified web backend (`:8001`):**

   ```bash
   cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend
   cp multi-arm.env.example .env
   echo "SO101_FE_DIST_DIR=/mnt/c/Robo-Arm-COS40005/robo-arm-app-main/dist" >> .env
   ~/.venvs/robo-be/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 3
   ```

6. **Open `http://localhost:8001`** in Chrome or Edge:
   - Click **EN** (top right) for English; use the **SO-101 | Franka Panda** toggle in the header anytime no task is running.
   - **SO-101:** select **SmolVLA (SO-101) · W8A16**, pick a cube color (`red` / `green` / `blue` / `yellow`), and press **Send command** (~40–55 s end-to-end).
   - **Franka Panda:** select **X-VLA (LIBERO) · W8A16**, pick or type a prompt, and press **Send command** (~15–60 s).
   - **STOP** halts immediately; press **Ready** before sending the next command.

### Single-arm & Wi-Fi shortcuts

- **SO-101 only (lighter laptop load):** Skip Step 4 (`demo_bridge`). X-VLA stays loaded in the board app but idles with no client. Use `--port 8767` in Step 2 (or keep `--all`), and `cp so101-board.env.example .env` in Step 5 (or keep `multi-arm.env.example` with default arm `so101`).
- **Franka Panda only:** Skip Step 3 (`so101sim`), and use `cp libero.env.example .env` in Step 5.
- **Over Wi-Fi / LAN instead of USB-C:** Skip Step 2 (`usb_tunnel.py`), find the board IP (`ping -4 -n 1 ventunoQ.local`), pass `--board-host <board IP>` in Step 4, and set `SO101_BOARD_URL=http://<board IP>:8767` in `.env` (Step 5).
- **Stop all WSL services:** `Ctrl+C` in each terminal, or run:
  ```bash
  pkill -f "usb_tunnel.py|board_server/app.py|demo_bridge.app|uvicorn app.main:app"
  ```
- **Fallback: previous two-process board setup.** If `user:vla-npu-dual` misbehaves, run X-VLA as its own App Lab app and SmolVLA from the board's venv (App Lab allows one app at a time, so stop the combined app first):
  ```powershell
  & $adb shell "arduino-app-cli app stop user:vla-npu-dual"
  & $adb shell "arduino-app-cli app start user:xvla-libero-npu"
  & $adb shell "nohup /home/arduino/onnx-qnn-experiment/venv/bin/python /home/arduino/smolvla_so101/smolvla_server.py --model-root /home/arduino/smolvla_so101_models --port 8767 >/tmp/smolvla_server.log 2>&1 < /dev/null &"
  ```
  To go back: `pkill -f smolvla_so101/smolvla_server.py` on the board, stop `user:xvla-libero-npu`, start `user:vla-npu-dual`.

### Verified demo commands

- **SO-101 (4-cube Milestone B):** `pick the red cube and put it in the box` · `pick the green cube and put it in the box` · `pick the blue cube and put it in the box` · `pick the yellow cube and put it in the box`
- **Franka Panda (LIBERO Goal, recorded 26 Nov 2026; [`demo_bridge/recordings/2026-11-26`](demo_bridge/recordings/2026-11-26/README.md)):**

| Verified for demo (10/10 succeeded) | Experimental (0/3 succeeded) |
| --- | --- |
| put the bowl on the plate · put the bowl on the stove · turn on the stove · open the middle drawer of the cabinet · put the wine bottle on the rack · put the wine bottle on top of the cabinet · put the cream cheese in the bowl · push the plate to the front of the stove · put the bowl on top of the cabinet · open the top drawer and put the bowl inside | New object-target combinations (e.g. "put the cream cheese on the plate"): arm carries the object over but often fails to release. Unparsed prompts run unscored until STOP |

### Troubleshooting

| What you see | What to do |
| --- | --- |
| "The board lost its link to MuJoCo" / `:8767` refuses connection | If the VENTUNO Q rebooted, ADB drops port forwards: restart Step 2 (`usb_tunnel.py --all`), check Step 1 (`app ps`), then press **Check the board again** → **Ready**. If only `:8767` is down, SmolVLA is restarting inside the app (the app relaunches it after 5–60 s); check `arduino-app-cli app logs user:vla-npu-dual` |
| `app start` fails with `app "…" is running` | App Lab runs one app at a time. Stop the running app (`arduino-app-cli app ps`, then `app stop <id>`) before starting `user:vla-npu-dual` |
| `user:vla-npu-dual` fails to start because port `8767` is in use | The old board-venv `smolvla_server.py` is still running: `& $adb shell "pkill -f smolvla_so101/smolvla_server.py"`, then start the app again |
| Board commands hang (`docker`, `systemctl`, `sudo`) and load climbs | Do not run `docker exec` / `docker run` / `docker top` by hand on the VENTUNO Q; on 3 Dec 2026 a manual `docker exec` wedged the board until a power cycle. Manage apps only with `arduino-app-cli`. Power-cycle the board if it is already stuck |
| "Stopped · press Ready" after reconnect or STOP | Expected safety behavior: the backend never resumes automatically. Press **Ready**, then send |
| Franka run ends with `sim_offline` or `telemetry_stale` | Ensure `.env` has `multi-arm.env.example`'s `25000 ms` timeout budget (LIBERO takes ~20–40 s to reset the scene in the background after a completed Panda run) |
| Cameras say "No picture yet" | `demo_bridge` is still preloading (`wait for scene libero_goal/8 ready`), or `so101sim` is not running on `:8000` |
| "address already in use" on `8000`, `8001`, or `8002` | Stop old processes: `pkill -f "board_server/app.py|demo_bridge.app|uvicorn app.main:app"` |

## Start here

| Guide | Purpose |
| --- | --- |
| [Run the web demo](#run-the-web-demo-so-101--franka-panda-on-ventuno-q-npu) | Unified **SO-101 + Franka Panda** NPU web demo runbook (USB-C & Wi-Fi) |
| [SO-101 board server & USB-C tunnel](so101_board/README.md) | VENTUNO Q All-NPU SmolVLA server, QNN HTP compiler, Milestone B metrics & USB-C tunnel |
| [VLA NPU App Lab app](app_lab/vla-npu-dual/README.md) | The board's boot app: X-VLA + SmolVLA all-NPU in one Arduino App Lab app; install & rollback |
| [SmolVLA Prefix HTP benchmark report](docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md) | All-NPU Stage 1 prefix compilation, parity, and latency benchmarks (`~0.37 s` NPU / `~0.50 s` E2E) |
| [Web console & FastAPI backend](robo-arm-app-main/README.md) | React/Three.js UI (SO-101 & Panda 3D viewers, arm switcher) and [backend modes](robo-arm-app-main/backend/README.md) |
| [LIBERO demo bridge](demo_bridge/README.md) | Bridge API, goal scoring, and 14-prompt recording |
| [Evidence policy](EVIDENCE_POLICY.md) | How to record and link evidence |
| [Handover](handover/README.md) | Verified setup, deployment, known issues and future work |
| [Project plans and Jira records](docs/project-management/README.md) | Uploaded plans, schedules, templates and backlog exports |
| [Technical records](docs/technical/README.md) | Requirements, decisions, benchmarks, assumptions and condensed reports |
| [Experiments](research/experiments/README.md) and [results](research/results/README.md) | Runnable research and recorded measurements |
| [Literature](research/literature/README.md) | References and earlier source notes |

## Repository layout

```text
Robo-Arm_sedoitensau/
├── README.md
├── EVIDENCE_POLICY.md
├── .gitignore
├── .github/
│   ├── ISSUE_TEMPLATE/
│   ├── pull_request_template.md
│   └── workflows/
├── robo-arm-app-main/    # unified React/Three.js web console + FastAPI backend (:8001)
├── so101_board/          # VENTUNO Q all-NPU SmolVLA server (:8767), HTP compiler & USB-C tunnel
├── so101sim/             # SO-101 MuJoCo simulator & board_server (:8000)
├── demo_bridge/          # Franka Panda LIBERO simulator bridge (:8002) -> X-VLA NPU (:8766/:8080)
├── app_lab/              # VENTUNO Q Arduino App Lab app: X-VLA + SmolVLA all-NPU (vla-npu-dual)
├── src/
├── tests/
├── research/
│   ├── literature/
│   ├── methodology/
│   ├── experiments/
│   └── results/
├── docs/
│   ├── technical/
│   │   ├── benchmarks/
│   │   ├── decisions/
│   │   ├── reports/
│   │   ├── requirements/
│   │   └── source-archives/
│   └── project-management/
│       ├── jira/
│       ├── plans/
│       ├── reproduce-arm/
│       └── templates/
├── evidence/
│   ├── product/
│   ├── research/
│   ├── process/
│   └── individual/
├── data/
├── handover/
└── SO-ARM100-main/       # imported source bundle; internal layout preserved
```

Folder READMEs link to the current records and retain templates for future work. The imported SO-ARM100 bundle stays together so its model, mesh and documentation paths remain valid.

## Folder purposes

| Folder | Use |
| --- | --- |
| [robo-arm-app-main](robo-arm-app-main/README.md) | Unified web console (SO-101 + Franka Panda 3D viewers, arm switcher) and [FastAPI backend](robo-arm-app-main/backend/README.md) |
| [so101_board](so101_board/README.md) | VENTUNO Q all-NPU SmolVLA HTTP server, Stage 1 HTP compiler tools, and pure USB-C multi-port tunnel |
| [so101sim](so101sim/README_VI.md) | SO-101 MuJoCo 4-cube LIBERO-style pick-and-place simulator and schema-v2 HTTP `board_server` |
| [demo_bridge](demo_bridge/README.md) | LIBERO Franka Panda simulation bridge, prompt goal parser, and X-VLA NPU TCP client |
| [app_lab/vla-npu-dual](app_lab/vla-npu-dual/README.md) | Arduino App Lab app (`user:vla-npu-dual`) serving X-VLA (`:8766/:8080`) and SmolVLA (`:8767`) on the VENTUNO Q NPU; install, rollback and verification notes |
| [src](src/README.md) and [tests](tests/README.md) | Shared implementation scaffolding and standalone smoke-test scenes |
| [research](research/methodology/README.md) | Literature, methods, experiments, notebooks and results |
| [docs/technical](docs/technical/README.md) | Requirements, architecture, benchmarks, interfaces and technical decisions |
| [docs/project-management](docs/project-management/README.md) | Working plans, decisions, risks and actions |
| [evidence](EVIDENCE_POLICY.md) | Product, research, process and individual evidence indexes |
| [data](data/README.md) | Data and model descriptions, versions and external storage links |
| [handover](handover/README.md) | Verified setup, deployment, known issues and future work |

## Using the template

1. Start work with a [task](.github/ISSUE_TEMPLATE/task.yml), [bug report](.github/ISSUE_TEMPLATE/bug_report.yml) or [research experiment](.github/ISSUE_TEMPLATE/research_experiment.yml). Link the assigned Jira issue when available.
2. Add code, tests or research records in the appropriate folder and link the resulting evidence from its evidence index.
3. Submit changes using [the pull request template](.github/pull_request_template.md), recording the checks actually performed and any AI assistance.
4. Update the handover guides with verified instructions as the project becomes runnable.

Starter entries marked TBD need team input or measured results. Replace them when the supporting information is available.

## Existing work

[Reproduce Arm](research/methodology/reproduce-arm/README.md) indexes the earlier methodology, [exploratory scripts](research/experiments/reproduce-arm/README.md), [CPU profiling results](research/results/stageC-laptop-cpu/README.md), and planning notes. Consult the current project plan before using its earlier schedule or scope assumptions. The [imported SO-ARM100 source](SO-ARM100-main/README.md) contains the mechanical and simulation resources; the standalone [MuJoCo smoke-test scene](tests/simulation/basic_test.xml) is under tests.

## Traceability

Jira issue → commit/PR with issue ID → evidence → Drive report → individual IC-SR reflection using STAR.

**Setup status:** the folder scaffold and issue/PR templates are present. Build tooling, automated workflows and GitHub repository settings still need team decisions.
