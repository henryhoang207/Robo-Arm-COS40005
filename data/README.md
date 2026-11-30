# Data and model asset index

Keep schemas, dataset/model descriptions, small deliberate fixtures, licences and versioned storage pointers here.

Bulk local assets in `raw/`, `processed/`, `models/` and `checkpoints/` are ignored by Git.

## Active model and deployment bundles (external storage / board)

| Asset | Purpose | Storage location | Version / size | Licence / access | Setup or schema |
| --- | --- | --- | --- | --- | --- |
| **X-VLA LIBERO NPU App Lab package** (`lerobot/xvla-libero`, W8A16) | All-NPU Franka Panda LIBERO policy served on VENTUNO Q (`:8766` TCP RPC, `:8080` HTTP status) | Arduino App Lab on VENTUNO Q (`user:xvla-libero-npu`) | `913 MB` (ORT 1.32.0, QNN 2.52.0, HTP v75) | LeRobot / Apache-2.0 (external package outside repo) | Two 360×360 RGB views (`agentview`, `wrist`), 7-DOF Panda state + free-text instruction → 30-step EEF/gripper action chunk |
| **SmolVLA SO-101 All-NPU bundle** (`smolvla_so101/selected_100000`, W8A16) | All-NPU 6-DOF SO-101 policy served by `so101_board/smolvla_server.py` (`:8767`) | Board `/home/arduino/smolvla_so101_models/` (`smolvla_prefix_npu/` + `smolvla_w8a16/` + fallback `smolvla_prefix/`) | `~442 MB` deployed (`siglip_vision_w8a16_ctx` 99.6 MB, `smollm_prefix_w8a16_ctx` 150.6 MB, `denoise_core_w8a16_htp_v2_ctx` 98.1 MB, `prefix_host_weights.npz` 95 MB) | Checkpoint weights kept outside Git; build/compiler tools in `so101_board/tools/` | `image1` = overhead (600×800), `image2` = wrist (480×640), 6-DOF joint state (rad ↔ deg/unit via `so101_board/smolvla_config.json`) → 50-step (exec `k=25`) joint targets in rad. Trained on real Project-IRA footage |
| **X-VLA SO-101 checkpoint & export bundle** | Fine-tuned 100k-step SO-101 X-VLA PyTorch checkpoint + FP32/W8A16 denoising core | External workstation/Drive storage (see [`docs/technical/benchmarks/XVLA_VentunoQ_HTP_Benchmark_Report.md`](../docs/technical/benchmarks/XVLA_VentunoQ_HTP_Benchmark_Report.md)) | `3.5 GB` safetensors + ONNX core (`0.094°` NPU MAE vs PyTorch) | External bundle | 20-dim proprio + VLM prefix → 50-step × 6-DOF joint targets in degrees |

Record camera/state/action fields, units, preprocessing and task coverage for robot data. Keep simulation and physical demonstrations identifiable. Aligned training demonstrations require an agreed recording procedure; app command logs alone do not establish a training dataset.
