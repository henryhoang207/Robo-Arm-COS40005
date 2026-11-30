# SmolVLA Stage 1 Prefix on Arduino VENTUNO Q (Hexagon HTP v75) — Compilation & Benchmark Report

**Date:** 30 November 2026  
**Hardware:** Arduino VENTUNO Q (Qualcomm Hexagon HTP v75 NPU, Linux `aarch64`)  
**Runtime:** `onnxruntime-qnn` 1.23.0 + `/usr/lib/libQnnHtp.so` (`session.disable_cpu_ep_fallback = 1`, `htp_graph_finalization_optimization_mode = 3`)  
**Checkpoint:** `smolvla_so101/selected_100000` (6-DOF SO-101, trained on Project-IRA desk-cleanup footage)  
**Source commit:** merged on `main` at `0dc911d` (`feat/smolvla-prefix-npu`)

---

## 1. Executive Summary

Prior to this work, only SmolVLA's **Stage 2 denoising core** (`denoise_core_w8a16_htp_v2.onnx`) ran on the VENTUNO Q Hexagon HTP NPU, while **Stage 1 prefix** (`prefix_fp16.onnx`) failed HTP graph finalization (`Error 1002`) and fell back to the ARM CPU, consuming **`~7.9 s`** out of every **`~8.5 s`** action chunk.

By extracting the exact FP32 weights from `prefix_fp32.onnx`, splitting the monolithic prefix into two clean rank-$\le 4$ HTP graphs plus lightweight NumPy host embeddings, applying selective W8A16 QDQ quantization, and introducing FP16-safe `1/32` RMSNorm pre-scaling, **all three SmolVLA stages now compile and execute strictly on Hexagon HTP v75 with zero CPU EP fallback**:

| Metric | Before (CPU Prefix + NPU Core) | After (All-NPU Cached Contexts) | Improvement |
| --- | ---: | ---: | ---: |
| **Cold server startup** | `12.9 – 15.0 s` | **`0.61 – 0.80 s`** | **~18–23× faster** |
| **Stage 1 Prefix (`SigLIP x2 + SmolLM`)** | `7,891.1 ms` (ARM CPU) | **`214.9 ms`** (`173.8` vision + `1.1` host + `42.4` LLM) | **36.7× faster** |
| **Stage 2 Denoise Core (10 Euler steps)** | `343.5 ms` | **`154.2 ms`** standalone / **`276.5 ms`** w/ host proj | **1.2–2.2× faster** |
| **Standalone pure NPU chunk (steady median, 5 chunks)** | `8,192 ms` | **`371.7 ms`** | **22.0× faster** |
| **Full E2E chunk (real MuJoCo frame + JPEG preprocess)** | `8,460.7 ms` | **`553.1 ms`** bench / **`~503 ms`** live web console | **15.3× faster** |
| **CPU EP fallback nodes** | Full Stage 1 on CPU | **`0`** (`session.disable_cpu_ep_fallback = 1`) | **100% NPU** |
| **Dual-NPU coexistence** | — | Coexists simultaneously with **X-VLA LIBERO NPU** (`:8766`/`:8080`) at **`38 °C`** NSP | Verified live |

---

## 2. Root Causes & Engineering Fixes

### 2.1 Why monolithic `prefix_fp16.onnx` failed HTP finalization (`Error 1002`)

1. **Duplicate 12-layer SigLIP vision tower:** The monolithic graph instantiated SigLIP twice (once per camera) and kept dynamic `Resize`/`Pad` and redundant all-true `Where`/`IsNaN` masks inside the NPU graph.
2. **190 MB embedding table in NPU memory:** `embed_tokens` (`[49280, 960]`) sat inside the graph as a giant `Gather`.
3. **Unsupported / rank-5 HTP ops:** PyTorch `apply_rope` exported **62 `ScatterND`** nodes, and GQA emitted rank-5 `Unsqueeze + Expand`.
4. **Layer 15 weight pruning:** Layer 15's `q_proj` is unused in SmolVLA's prefix KV export and pruned in `prefix_fp32.onnx`; the extractor skips `q_proj` on layer 15 (`is_last=True`).

### 2.2 Clean Split Graph Architecture (`so101_board/tools/build_prefix_htp.py`)

Every tensor in both NPU graphs has static shape, rank $\le 4$, `Reshape(allowzero=0)`, and zero `ScatterND`, `Reciprocal`, `Expand`, `IsNaN`, or `CumSum` ops:

| Stage | Artifact on VENTUNO Q (`/home/arduino/smolvla_so101_models/smolvla_prefix_npu/`) | Size | Graph Details |
| --- | --- | ---: | --- |
| **Preprocess** | Host PIL (`smolvla_runner.py`) | — | Direct 512×384 aspect-preserving pad to `[1, 3, 512, 512]` (replaces in-graph Resize/Pad) |
| **Stage 1A (NPU)** | `siglip_vision_w8a16_ctx.onnx` + `_qnn.bin` | `99.6 MB` (`96.3 MB` QDQ, `695` nodes) | Single shared 12-layer SigLIP + pixel-shuffle + connector (`[1, 3, 512, 512] -> [1, 64, 960]`), invoked twice (overhead + wrist) |
| **Host Embed (CPU)** | `prefix_host_weights.npz` | `95.0 MB` | FP16 `[49280, 960]` `embed_tokens`, `state_proj`, `embed_scale`, RoPE `cos`/`sin`, `le_mask` (`1.1 ms` on ARM CPU) |
| **Stage 1B (NPU)** | `smollm_prefix_w8a16_ctx.onnx` + `_qnn.bin` | `150.6 MB` (`142.9 MB` QDQ, `1,520` nodes) | 16-layer SmolLM prefix + odd-layer expert K/V projections; `Split + Concat` RoPE (0 `ScatterND`), rank-4 `Transpose+Reshape+Concat` GQA |
| **Stage 2 (NPU)** | `denoise_core_w8a16_htp_v2_ctx.onnx` + `_qnn.bin` | `98.1 MB` | 10-step Euler flow-matching denoising core (cached QNN context binary) |

Total deployed footprint: **`~442 MB`**.

### 2.3 Quantization Calibration & Selective W8A16 Recipe

1. **ORT 1.27 calibrator OOM & silent-drop bug:** Buffering all calibration tensors caused host `bad allocation`, while `CalibMaxIntermediateOutputs` in ORT 1.27 cleared `intermediate_outputs` without calling `compute_data()`. Fixed by streaming 1 calibration sample at a time via `create_calibrator` + `calibrator.collect_data(DictReader([feed]))` + `QDQQuantizer`.
2. **Selective weight-op W8A16 quantization:** Quantizing all ops (`RMSNorm`, `LayerNorm`, `RoPE`, `Softmax`, attention matmuls) degraded Layer 0 `k0` and caused **`36.7°`** action MAE. Restricting W8A16 QDQ (`QInt8` per-channel weights / `QUInt16` activations) strictly to weight `Conv`/`MatMul` ops (excluding `_qk_mm` and `_pv_mm`, keeping norms/RoPE/softmax float, and setting causal mask fill to `-100.0` for finer `UINT16` range) reduced CPU-QDQ action MAE from **`36.7°` → `0.2164°`**.

### 2.4 Solving On-Silicon FP16 Overflow in `RMSNorm` (`2.45° → 0.5921°`)

During the first on-silicon HTP parity test, QNN HTP (`enable_htp_fp16_precision = 1`) showed **`2.45°`** action MAE despite **`0.2164°`** CPU-QDQ MAE. Root cause: `img_emb` scaled by `sqrt(960) ≈ 30.98` reached magnitudes up to **`2,532.5`**, so squaring inside Layer 0 `RMSNorm` produced `x^2 ≈ 6.4 × 10^6 > 65,504` (FP16 max), overflowing to `Inf`/`NaN` in HTP FP16 paths.

**Fix:** Pre-scale `RMSNorm` inputs by `1/32` (`xs = x * (1/32)`, then `Mul(xs, xs)` instead of `Pow`, with scaled `eps / 1024`), keeping intermediate squares strictly inside FP16 range without altering the mathematical output. On-silicon HTP action MAE dropped immediately from **`2.45°` → `0.5921°`**.

---

## 3. Verification Gates & Parity Results

| Gate / Check | Setup | Measured Result | Verdict |
| --- | --- | --- | --- |
| **Hard Gate 1 (FP32 Split Exactness)** | Split FP32 `siglip_vision` + host embed + `smollm_prefix` vs monolithic `prefix_fp32.onnx` across all 32 K/V outputs | **`2.13e-05` max / `7.28e-07` mean** abs diff | **Pass** |
| **Hard Gate 2 (W8A16 CPU-QDQ Parity)** | W8A16 QDQ prefix + W8A16 core vs `prefix_fp16.onnx` + core, 4 validation frames × 10 Euler steps | **`0.2164°` action MAE** (beats `0.306°` reference W8A16 report) | **Pass** |
| **On-Silicon HTP Parity (Real Frame)** | All-NPU cached QNN contexts on VENTUNO Q vs `prefix_fp16.onnx` CPU baseline on a real `so101sim` MuJoCo frame | **`0.5921°` action MAE**; `553.1 ms` vs `8,460.7 ms` (**`15.3×`**) | **Pass** |
| **Standalone Steady-State Benchmark** | 5 consecutive chunks on VENTUNO Q (`compile_prefix_npu_board.py`, strict HTP) | `vision_x2 = 173.8 ms`, `host_embed = 1.1 ms`, `llm = 42.4 ms`, `core_10step = 154.2 ms`, **`total = 371.7 ms`** (**`22.0×`** vs `8,192 ms`) | **Pass** |
| **Live Browser E2E + Dual-NPU Soak** | Unified Web UI (`http://localhost:8001`) over pure USB-C (`usb_tunnel.py --all`), `so101sim` + `smolvla_server.py` + App Lab `user:xvla-libero-npu` | **67 s** continuous SO-101 run (~28 chunks), **`Pipeline AI 503 ms`**, `Tracking Good (0.1°)`, clean `STOP → Ready`, immediate live switch to Franka Panda (`Board OK`, **`38 °C`** NSP) | **Pass** |

---

## 4. Scope & Limitations

- All benchmarks above verify **inference correctness, speed, thermal coexistence, and closed-loop control plumbing** on the Arduino VENTUNO Q Hexagon HTP v75 NPU.
- The benchmarked checkpoint (`smolvla_so101/selected_100000`) was trained on real Project-IRA robot footage rather than the `so101sim` 4-ball MuJoCo scene; reliable grasping in `so101sim` requires sim-trained weights (Milestone B), which can be recompiled with the exact same pipeline (`so101_board/tools/build_prefix_htp.py` + `compile_prefix_npu_board.py`).
- Simulation and board NPU measurements do not establish physical SO-101 arm task success.
