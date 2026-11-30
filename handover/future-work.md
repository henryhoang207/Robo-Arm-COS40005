# Future work

Evidence-based next steps derived from measured results and remaining Semester 1 / Semester 2 gaps.

| Proposed work | Supporting evidence / gap | Expected benefit | Dependency | Priority / owner |
| --- | --- | --- | --- | --- |
| **Milestone B: Sim-trained SO-101 policy checkpoint** | Milestone A verified the all-NPU SmolVLA pipeline (`~503 ms` E2E), but the current `smolvla_so101` checkpoint was trained on real Project-IRA footage and cannot reliably grasp the `so101sim` 4-ball scene | Closed-loop SO-101 task success in `so101sim` matching the live reliability of the LIBERO Panda demo | Collect/generate aligned `so101sim` demonstrations (overhead + wrist cameras, matched joint convention) and fine-tune SmolVLA or X-VLA; re-run `so101_board/tools/build_prefix_htp.py` + `compile_prefix_npu_board.py` | **High** — AI + IoT |
| **Package `smolvla_server.py` as an Arduino App Lab app** | Currently started via `adb shell` while X-VLA runs as an App Lab container (`user:xvla-libero-npu`) | One-click launch & lifecycle management alongside X-VLA without manual ADB commands | Stable Milestone B model bundle (~442 MB) | **Medium** — Integration / IoT |
| **Scored multi-trial benchmark campaign (`SO101_MODE=scored`)** | Backend trial matrix (`tools/run_campaign.py`, export `.zip`, T1–T19 tests) is ready, while live demos so far ran in `dev` mode | Formal comparable success-rate, p50/p95 latency, memory, and thermal evidence across profiles for final report | Milestone B checkpoint + frozen seed table | **High** — AI + SoftDev |
| **Physical SO-101 arm integration & calibration (Semester 2)** | All current demonstrations run against MuJoCo/LIBERO simulators; physical joint limits, zero offsets, safety stops, and MCU watchdog path (`STM32H5F5`) are not yet tested on hardware | End-to-end physical manipulation on the real SO-101 arm | Physical SO-101 hardware arrival, signed hardware limit/e-stop decision, camera calibration | **Semester 2** — Full team (IoT lead) |
| **Investigate X-VLA App Lab intermittent auto-stop** | App Lab container stopped 3 times on 26 Nov (11–40 min uptime) with no logged error | Unattended multi-hour exhibition reliability | Board systemd/App Lab container logs & memory watchdog inspection | **Medium** — IoT / Integration |
| **Ball-in-bowl `so101sim` scene API (Decision 0009)** | `so101sim/board_server` currently exposes the 4-ball-into-box scene; ball-in-bowl scene has no schema-v2 HTTP API yet | Direct parity with Decision 0009 scene specification | IoT `so101sim` scene/API update | **Low** — IoT |

Distinguish work needed to meet current Semester 1 acceptance criteria from Semester 2 physical-arm work and optional extensions (speech, cloud/AWS, OTA).
