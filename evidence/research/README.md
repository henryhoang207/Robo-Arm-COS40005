# Research evidence index

Link literature notes, methods, experiments and measured results.

| Area / Issue | Question | Source/protocol/experiment | Result artifact | Finding/limits | Contributor |
| --- | --- | --- | --- | --- | --- |
| Joint convention check | Do dataset and MuJoCo SO-101 joint signs/offsets align? | `research/experiments/001-dataset-sim-joint-convention-check/README.md` | `research/results/001-dataset-sim-joint-convention-check/README.md` | Recorded FK convention CSV comparison (`so101_board/smolvla_config.json` captures Project-IRA `zero_rad` and `rad_per_unit` calibration) | Team |
| Laptop CPU profiling | What is the baseline CPU inference latency before board acceleration? | `research/experiments/reproduce-arm/README.md` | `research/results/stageC-laptop-cpu/README.md` | Recorded laptop CPU profiling measurements; baseline only, not board performance | Team |
| SO-101 simulation validation | Does `so101sim` meet simulator readiness checks? | `docs/technical/initial-simulator-selection.md` | `research/results/SO101-47-simulation-validation/SO101-47-simulation-validation.md` | Documented simulation validation outputs | Team |
| X-VLA LIBERO on VENTUNO Q HTP v75 | Can X-VLA run all-NPU on VENTUNO Q and follow free prompts in LIBERO Goal? | `demo_bridge/record_prompts.py` (14 prompts, one try each, 26 Nov 2026) | `demo_bridge/recordings/2026-11-26/README.md` | **10/10** LIBERO Goal instructions succeeded (`335–432 ms` board total, `~315 ms` NPU); **0/3** unseen object/place combinations succeeded | henryhoang207 |
| SmolVLA Stage 1 Prefix on VENTUNO Q HTP v75 | Can monolithic `prefix_fp16.onnx` (HTP Error `1002`) be refactored to run 100% on Hexagon HTP v75 without accuracy collapse? | `so101_board/tools/build_prefix_htp.py` + `compile_prefix_npu_board.py` (Hard Gate 1 FP32, Hard Gate 2 W8A16 CPU-QDQ, on-silicon HTP parity & latency) | `docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md` | **Yes:** Hard Gate 1 `2.13e-05` max diff; Hard Gate 2 `0.2164°` MAE (beats `0.306°` ref); on-silicon HTP `0.5921°` MAE after `1/32` RMSNorm FP16-safe scaling; Stage 1 prefix `7,891 ms → 214.9 ms` (`36.7×`), E2E chunk `8,461 ms → 503–553 ms` (`15.3×`), steady pure NPU `371.7 ms` (`22.0×`). Evaluated on SO-101 Project-IRA checkpoint; grasping in MuJoCo still requires sim-trained weights | henryhoang207 |

Follow [the evidence policy](../../EVIDENCE_POLICY.md). Simulation and board NPU evidence do not establish physical SO-101 hardware performance.
