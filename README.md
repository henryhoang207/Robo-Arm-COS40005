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

## Run the X-VLA web demo

The demo is a web page where you type a request, such as "put the bowl on the stove", and watch a simulated robot arm do it. The model is X-VLA (LIBERO, W8A16), and it runs on the VENTUNO Q board's NPU. The LIBERO simulation runs on the laptop. The page shows both cameras, a real-time 3D Franka Panda viewer with the live planned end-effector trajectory, the 7-joint table, the board's timing, and whether the request succeeded.

```text
Browser ──▶ Web backend (robo-arm-app-main, :8001) ──▶ Demo bridge (demo_bridge, :8002) ──▶ VENTUNO Q board (:8766 / :8080)
            LIBERO or multi-arm mode                     runs the LIBERO simulation          X-VLA on the NPU (LAN or USB-C)
```

Details: [`demo_bridge/README.md`](demo_bridge/README.md) (bridge API, what to expect), [`so101_board/README.md`](so101_board/README.md) (all-NPU SmolVLA server & pure USB-C tunnel), and [`robo-arm-app-main/backend/README.md`](robo-arm-app-main/backend/README.md) (all backend modes including unified multi-arm).

### One-time setup (demo laptop: Windows with WSL2 Ubuntu)

1. **Board.** The **X-VLA LIBERO NPU** app (`user:xvla-libero-npu`) is installed in Arduino App Lab on the board. Its package (913 MB, models included) is kept outside this repo.
2. **Clone this repo inside WSL**, on the Linux filesystem rather than `/mnt/c`, because the backend's SQLite database needs it:

   ```bash
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git ~/Robo-Arm-COS40005
   ```

3. **Python environment for the bridge**, `~/libero`: LeRobot 0.6.1 with LIBERO (see LeRobot's LIBERO install guide), plus the web server:

   ```bash
   ~/libero/bin/pip install fastapi==0.165.0 "uvicorn[standard]==0.54.0"
   ```

4. **Python environment for the web backend:**

   ```bash
   python3 -m venv ~/.venvs/robo-be
   ~/.venvs/robo-be/bin/pip install -r ~/Robo-Arm-COS40005/robo-arm-app-main/backend/requirements.txt
   ```

5. **Build the web page** on Windows (Node 20 or later; WSL has no Node). Use a separate clone of `main`, so the build never touches a working copy that's on another branch:

   ```powershell
   git clone https://github.com/henryhoang207/Robo-Arm-COS40005.git C:\Robo-Arm-COS40005
   cd C:\Robo-Arm-COS40005\robo-arm-app-main
   npm ci
   npm run build
   ```

   To update later: `git pull`, then `npm ci` and `npm run build` again.

First-time setup took about 10 minutes on the lab network: about 2 minutes per clone, 2 for `npm ci` and 5 for the pip installs.

### Every demo

1. **Start the board app.** In App Lab, start **X-VLA LIBERO NPU**. The board's IP address changes from day to day (10.1.0.119 on 26 Nov, 10.1.0.113 on 27 Nov). Find today's address from Windows:

   ```powershell
   ping -4 -n 1 ventunoQ.local
   ```

   Then check that the app answers on that address; this should show `"mode": "full-onboard-stage1+stage2"`:

   ```bash
   curl http://<board IP>:8080/api/status
   ```

2. **WSL terminal 1: the bridge.** Wait until the log shows `scene libero_goal/8 ready`. That takes 1 to 2 minutes, because the bridge prepares the demo scene before the first request.

   ```bash
   cd ~/Robo-Arm-COS40005 && git pull   # if the frontend changed, also rebuild the page (setup step 5)
   MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/libero/bin/python -m demo_bridge.app --board-host <board IP>
   ```

3. **WSL terminal 2: the web backend** in LIBERO mode. Use `libero.env.example` as it is: its timings let runs ride out the bridge's 1–3 s pause after each run. The last line points at the page built in setup step 5.

   ```bash
   cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend
   cp libero.env.example .env
   echo "SO101_FE_DIST_DIR=/mnt/c/Robo-Arm-COS40005/robo-arm-app-main/dist" >> .env
   ~/.venvs/robo-be/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 3
   ```

4. **Open `http://localhost:8001`** in Chrome or Edge. The page opens in Vietnamese; **EN** at the top right switches to English. You should see a prompt box, both cameras showing the table, and the Franka Panda joint table.

### Running it

1. In **AI profile**, choose **X-VLA (LIBERO) · W8A16**.
2. Type a request, or pick one from the suggestions. The line under the box shows what will be checked, for example "Will check: put the bowl on the stove".
3. Press **Send command**. The arm moves in bursts: 30 steps, then a pause of about 0.5–1 s while the board computes the next 30. A run takes about 15–60 s.
4. **STOP** halts the run at once; press **Ready** before the next request.

Which requests to use (recorded 26 Nov 2026, one try each; [`demo_bridge/recordings/2026-11-26`](demo_bridge/recordings/2026-11-26/README.md)):

| Use for the demo (10/10 succeeded) | Experimental (0/3 succeeded) |
| --- | --- |
| put the bowl on the plate · put the bowl on the stove · turn on the stove · open the middle drawer of the cabinet · put the wine bottle on the rack · put the wine bottle on top of the cabinet · put the cream cheese in the bowl · push the plate to the front of the stove · put the bowl on top of the cabinet · open the top drawer and put the bowl inside | New combinations, such as "put the cream cheese on the plate": the arm usually carries the object over but doesn't let go, and the run fails after about 2 minutes. Requests the bridge can't parse run unscored until you press STOP |

### If something goes wrong

| What you see | What to do |
| --- | --- |
| A board warning in the status bar, or a banner saying the board lost its link | Either the App Lab app has stopped (it stopped by itself several times on 26 Nov), or the board's IP changed. Restart the app in App Lab, or find the new IP (`ping -4 -n 1 ventunoQ.local`) and restart the bridge with `--board-host <new IP>`. The backend can keep running |
| "Stopped · press Ready" after the board comes back | Expected: the backend never resumes by itself after losing the board. Press **Ready**, then send |
| The page shows the SO-101 command form instead of the prompt box | The backend was not up yet. The page retries every 2 s; if it doesn't switch, reload |
| A run ends with `sim_offline` or `telemetry_stale` | The backend is not using `libero.env.example`'s timings. Copy it to `.env` again and restart the backend |
| The cameras say "No picture yet" | The bridge has not finished preparing the scene. Wait for `scene libero_goal/8 ready` |
| "address already in use" on 8001 or 8002 | An old backend or bridge is still running: `pkill -f "uvicorn app.main:app"` or `pkill -f demo_bridge.app` |

To stop: Ctrl+C in both WSL terminals. The board app can stay running.

### Run the SO-101 SmolVLA board demo (Milestone B — 4-cube LIBERO-style scene)

Runs the 6-DOF SO-101 MuJoCo 4-cube pick-and-place simulation (`so101sim/board_server`, `:8000`) driven live by sim-trained **SmolVLA SO-101 W8A16** (`smolvla_4cube_v5_firm_expert/001000`, **95.0%** unseen 4-color closed-loop success in PyTorch and **5/5** real-silicon VENTUNO Q grasps) on the VENTUNO Q Hexagon HTP v75 NPU (`so101_board/smolvla_server.py`, `:8767`, `387.6 ms` standalone NPU / `~505–555 ms` live E2E) through the unified web console (`:8001`, showing the SO-101 3D URDF, Command ghost, 6-joint table, 4-color cube selector, and both cameras).

> **Scope:** Milestone B validates closed-loop All-NPU grasping across all 4 cube colors (`red`, `green`, `blue`, `yellow`) in `so101sim`, live `STOP → Ready` recovery, and simultaneous `SO-101 ↔ Franka Panda` coexistence on the same VENTUNO Q board. Physical SO-101 hardware deployment remains Semester 2.

1. **VENTUNO Q board (USB-C, default):**
   Ensure the Milestone B All-NPU bundle (`435 MB`: `smolvla_prefix_npu/` compiled QNN HTP context binaries + `smolvla_w8a16/`) is in `/home/arduino/smolvla_so101_models/` and `so101_board/` scripts are in `/home/arduino/smolvla_so101/`, then start the persistent self-healing server on the board (recycles the isolated NPU worker every 45 chunks in ~1.0 s to keep long sessions leak-free):

   ```powershell
   adb shell "/home/arduino/onnx-qnn-experiment/venv/bin/python /home/arduino/smolvla_so101/smolvla_server.py --model-root /home/arduino/smolvla_so101_models --port 8767"
   ```

   In a WSL terminal, expose the board over USB-C on WSL `127.0.0.1:8767` (works under WSL2 NAT with zero firewall rules):

   ```bash
   cd ~/Robo-Arm-COS40005 && python3 so101_board/usb_tunnel.py --port 8767
   ```

   Check readiness from WSL: `curl http://127.0.0.1:8767/api/status` (shows `"all_on_npu": true`, `"prefix_provider": "QNNExecutionProvider"`, `"core_provider": "QNNExecutionProvider"`). To use LAN instead of USB-C, skip `usb_tunnel.py` and set `SO101_BOARD_URL=http://<board IP>:8767` in `.env`.

2. **WSL terminal 1: SO-101 MuJoCo (`board_server`, `:8000`):**

   ```bash
   cd ~/Robo-Arm-COS40005/so101sim/board_server
   MUJOCO_GL=egl GALLIUM_DRIVER=llvmpipe LP_NUM_THREADS=2 ~/.venvs/so101sim/bin/python app.py --mode local --no-viewer --camera-fps 2
   ```

   *(Software `llvmpipe` capped to `LP_NUM_THREADS=2` with `--camera-fps 2` avoids GPU contention with the browser's Three.js 3D viewer and leaves CPU cores free for LIBERO `demo_bridge` on WSL2.)*

3. **WSL terminal 2: web backend (`:8001`):**

   ```bash
   cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend
   cp so101-board.env.example .env
   echo "SO101_FE_DIST_DIR=/mnt/c/Robo-Arm-COS40005/robo-arm-app-main/dist" >> .env
   ~/.venvs/robo-be/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 3
   ```

4. **Open `http://localhost:8001`**, choose **SmolVLA (SO-101) · W8A16**, pick a cube color (`red` / `green` / `blue` / `yellow`), and press **Send command**.

### Run both arms in one Web UI (SO-101 ↔ Franka Panda over USB-C)

Switch live between **SO-101** (`so101sim` + SmolVLA) and **Franka Panda** (LIBERO `demo_bridge` + X-VLA) from the header toggle at `http://localhost:8001` without editing `.env` or restarting the backend:

1. **VENTUNO Q board (both servers on the board):**
   Start **X-VLA LIBERO NPU** (`:8766` / `:8080`) in Arduino App Lab (or `arduino-app-cli app start user:xvla-libero-npu`) and start `smolvla_server.py` (`:8767`) via ADB.
2. **WSL USB-C tunnel (all 3 board ports over USB-C):**

   ```bash
   cd ~/Robo-Arm-COS40005 && python3 so101_board/usb_tunnel.py --all
   ```

3. **WSL simulators (side by side):**
   - SO-101 (`:8000`): `cd ~/Robo-Arm-COS40005/so101sim/board_server && MUJOCO_GL=egl GALLIUM_DRIVER=llvmpipe LP_NUM_THREADS=2 ~/.venvs/so101sim/bin/python app.py --mode local --no-viewer --camera-fps 2`
   - Franka Panda (`:8002`): `cd ~/Robo-Arm-COS40005 && MUJOCO_GL=egl GALLIUM_DRIVER=d3d12 ~/libero/bin/python -m demo_bridge.app --board-host 127.0.0.1`
4. **WSL unified web backend (`:8001`):**

   ```bash
   cd ~/Robo-Arm-COS40005/robo-arm-app-main/backend
   cp multi-arm.env.example .env
   echo "SO101_FE_DIST_DIR=/mnt/c/Robo-Arm-COS40005/robo-arm-app-main/dist" >> .env
   ~/.venvs/robo-be/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 3
   ```

5. **Open `http://localhost:8001`** and use the **SO-101 | Franka Panda** toggle in the header whenever no task is running.

## Start here

| Guide | Purpose |
| --- | --- |
| [Run both arms in one Web UI](#run-both-arms-in-one-web-ui-so-101--franka-panda-over-usb-c) | Unified live **SO-101 ↔ Franka Panda** demo over pure USB-C |
| [Run the X-VLA web demo](#run-the-x-vla-web-demo) | Franka Panda LIBERO + X-VLA NPU demo runbook |
| [Run the SO-101 SmolVLA board demo](#run-the-so-101-smolvla-board-demo-milestone-b--4-cube-libero-style-scene) | SO-101 MuJoCo 4-cube + All-NPU SmolVLA Milestone B demo runbook |
| [SO-101 board server & USB-C tunnel](so101_board/README.md) | VENTUNO Q all-NPU SmolVLA server, QNN HTP prefix compiler, and multi-port USB-C tunnel |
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
