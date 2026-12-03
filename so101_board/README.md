# `so101_board/` — VENTUNO Q All-NPU SmolVLA Server, HTP Compiler & Pure USB-C Tunnel

This package runs **SmolVLA (SO-101, W8A16)** 100% on the **Arduino VENTUNO Q Qualcomm Hexagon HTP v75 NPU** (`0` CPU EP fallback) and provides the pure USB-C multi-port tunnel that connects both **SO-101** (`:8767`) and **Franka Panda X-VLA** (`:8766` / `:8080`) into WSL2.

For the full compilation write-up, root-cause analysis of HTP `Error 1002` and FP16 RMSNorm overflow, and parity benchmarks, see [`docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md`](../docs/technical/benchmarks/SmolVLA_Prefix_VentunoQ_HTP_Report.md).

## Files

| File | Runs on | Purpose |
| --- | --- | --- |
| `smolvla_server.py` | VENTUNO Q (`:8767`) | Persistent stdlib-only HTTP inference server (`GET /api/status`, `POST /api/infer`) with isolated `SubprocessRunner` (`--recycle-every 45` chunks in ~1.0 s + automatic respawn on transient QNN Error `1100`) using `/home/arduino/onnx-qnn-experiment/venv/bin/python` |
| `smolvla_runner.py` | VENTUNO Q (or host test) | Loads all-NPU split prefix + denoise core QNN context binaries (auto-fallback to `prefix_fp16.onnx`), runs PIL 512×384 aspect-preserving preprocess, host NumPy embeddings, 10-step Euler flow matching, and configurable rad ↔ native/unit joint conversion |
| `smolvla_config.json` | Shared | Joint names, native MuJoCo radian scale (`zero_rad = 0`, `rad_per_unit = 1`, `gripper_clip = null`), Milestone B `action_norm` and `state_norm`, camera mapping (`image1 = overhead`, `image2 = wrist`), `euler_steps = 10` |
| `usb_tunnel.py` | WSL2 host | Pure USB-C `adb.exe forward` + relay from WSL `127.0.0.1` to Windows `127.0.0.1` (pooled Windows stdio workers for HTTP `:8767` & `:8080`; bit-exact `O_BINARY` socket pumps for X-VLA raw TCP `:8766`) |
| `tools/train_so101_sim_smolvla.sh` | GPU workstation (`sol1`) | Reproducible LeRobot SmolVLA fine-tuning wrapper for `so101sim` datasets |
| `tools/export_smolvla_all_npu.py` | GPU workstation (`sol1`) | Exports a fine-tuned PyTorch SmolVLA checkpoint directly into All-3-Stage W8A16 ONNX (`siglip_vision_w8a16.onnx`, `smollm_prefix_w8a16.onnx`, `denoise_core_w8a16_htp_v2.onnx`, `prefix_host_weights.npz`, `io_proj_weights.npz`, `smolvla_config.json`) and verifies Hard Gates 1 & 2 |
| `tools/build_prefix_htp.py` | Build workstation | Extracts exact FP32 weights from `prefix_fp32.onnx`, splits into HTP-native `siglip_vision_w8a16.onnx` + `prefix_host_weights.npz` + `smollm_prefix_w8a16.onnx`, runs streaming W8A16 QDQ quantization and Hard Gates 1 & 2 |
| `tools/compile_prefix_npu_board.py` | VENTUNO Q | Compiles Stage 1A, Stage 1B, and Stage 2 strictly on `QNNExecutionProvider` (`session.disable_cpu_ep_fallback = 1`, `opt_level = 3`) into cached QNN context binaries (`*_ctx.onnx` + `*_ctx_qnn.bin`) and runs on-silicon parity + latency benchmarks |
| `tests/test_smolvla_server.py` | Host / WSL2 | 13 unit & integration tests covering HTTP endpoints, request validation, serialized inference, `SubprocessRunner` QNN recovery, pooled HTTP concurrency, and bit-exact `O_BINARY` TCP framing |

## Quick Start (Pure USB-C)

### 1. Start the persistent all-NPU server on VENTUNO Q

> **Demos now run SmolVLA inside the App Lab app [`app_lab/vla-npu-dual`](../app_lab/vla-npu-dual/README.md)** (`user:vla-npu-dual`, the board's boot app, together with X-VLA). It uses copies of these files adapted to App Lab's onnxruntime-qnn plugin. The board-venv command below is the fallback; stop `user:vla-npu-dual` first, since both use `:8767`.

Models (~442 MB total) live on the board under `/home/arduino/smolvla_so101_models/` (`smolvla_prefix_npu/` + `smolvla_w8a16/`, plus optional `smolvla_prefix/` fallback), and `smolvla_server.py`, `smolvla_runner.py`, `smolvla_config.json` live in `/home/arduino/smolvla_so101/`:

```powershell
adb shell "/home/arduino/onnx-qnn-experiment/venv/bin/python /home/arduino/smolvla_so101/smolvla_server.py --model-root /home/arduino/smolvla_so101_models --port 8767"
```

Expected startup log (`~0.6–0.8 s` from cached QNN contexts):

```text
SmolVLA ready in 0.8 s: {"prefix": "siglip_vision_w8a16_ctx.onnx", "prefix_provider": "QNNExecutionProvider", "core": "denoise_core_w8a16_htp_v2_ctx.onnx", "core_provider": "QNNExecutionProvider", "all_on_npu": true, ...}
Listening on http://0.0.0.0:8767 (/api/status, /api/infer)
```

### 2. Start the WSL2 USB-C tunnel

Under WSL2 NAT, Windows `adb.exe forward` binds Windows `127.0.0.1` only. Run `usb_tunnel.py` in WSL2 to forward all board ports to WSL `127.0.0.1` with zero Wi-Fi or Windows Firewall rules:

```bash
# Unified multi-arm mode (SmolVLA HTTP :8767 + X-VLA HTTP :8080 + X-VLA TCP :8766):
python3 so101_board/usb_tunnel.py --all

# Or SO-101 SmolVLA only:
python3 so101_board/usb_tunnel.py --port 8767
```

Verify from WSL:

```bash
curl http://127.0.0.1:8767/api/status
```

## HTTP API (`:8767`)

- **`GET /api/status`** — Lightweight, non-blocking health and telemetry endpoint (never blocks behind `/api/infer` in `usb_tunnel.py` thanks to the HTTP worker pool):
  - Returns `ok`, `ready`, `all_on_npu`, `prefix_provider`, `core_provider`, `chunks_served`, `last_timings_ms`, and `nsp_temps_c`.
- **`POST /api/infer`** — Serialized inference request (`Content-Type: application/json`, 16 MB ceiling):
  - Request: `{overhead_jpeg_b64, wrist_jpeg_b64, joint_positions_rad[6], task, k?, seed?}`
  - Response: `{ok, actions_rad[k][6], timings_ms: {prefix_ms, vision_ms, host_embed_ms, llm_ms, core_ms, total_ms, ...}, chunks_served}`

## Measured Performance (VENTUNO Q Hexagon HTP v75)

### Milestone B — 4-Cube Sim-Trained SmolVLA (`smolvla_4cube_v5_firm_expert/001000`, 2 Dec 2026)

| Metric | Value | Notes |
| --- | --- | --- |
| PyTorch unseen 4-color eval (`±8 mm`, `k=25`) | **`19/20` (95.0%)** | `red 5/5`, `green 5/5`, `blue 4/5`, `yellow 5/5` (`20/20` grasped, `0` knock-offs) |
| Hard Gate 1 (FP32 177-tok ONNX vs PyTorch) | **`0.0629°` MAE** | `0.001098 rad` MAE, `0.005670 rad` max |
| Hard Gate 2 (All-3-Stage W8A16 QDQ vs FP32) | **`0.1382°` MAE** | `0.002411 rad` MAE (`0.014°` Stage 2 core alone) |
| On-device bundle size (cached HTP contexts) | **`435 MB`** | Strict `QNNExecutionProvider`, `0` CPU fallback, `spill_bytes=0` |
| Cold cache load / worker recycle | **`0.71 s` / `~1.0 s`** | `SubprocessRunner` recycles every 45 chunks to prevent QNN Error `1100` |
| Standalone pure NPU chunk (steady median) | **`387.6 ms`** | `183.4` SigLIP×2 + `1.3` host + `41.0` SmolLM + `162.1` 10-step core |
| Live E2E Web UI chunk latency (USB-C) | **`505 – 556 ms`** | Verified live closed-loop **5/5 (100%)** real-silicon grasps across all 4 cube colors |

### Milestone A — Baseline CPU Prefix vs All-NPU Speedup (30 Nov 2026)

| Metric | Before (CPU Prefix + NPU Core) | After (All-NPU Cached Contexts) | Speedup |
| --- | ---: | ---: | ---: |
| Cold server startup | `12.9 – 15.0 s` | **`0.61 – 0.80 s`** | **~18–23×** |
| Stage 1 Prefix (`SigLIP x2 + SmolLM`) | `7,891 ms` (ARM CPU) | **`214.9 ms`** (`173.8` vision + `1.1` host + `42.4` LLM) | **36.7×** |
| Stage 2 Denoise Core (10 Euler steps) | `343.5 ms` | **`154.2 ms`** standalone / **`276.5 ms`** w/ host proj | **1.2–2.2×** |
| Standalone pure NPU chunk (steady median) | `8,192 ms` | **`371.7 ms`** | **22.0×** |
| Full live E2E chunk (incl. JPEG preprocess) | `8,461 ms` | **`503 – 553 ms`** | **15.3×** |
| Numerical parity vs `prefix_fp16.onnx` | Baseline | **`0.2164°`** CPU-QDQ / **`0.5921°`** on-silicon HTP MAE | `0` CPU fallback |

Both `smolvla_server.py` (`:8767`) and App Lab `user:xvla-libero-npu` (`:8766` / `:8080`) run concurrently on the same VENTUNO Q board at `~38 °C` NSP thermal sensors. Since 3 Dec 2026 both run in one App Lab app, [`app_lab/vla-npu-dual`](../app_lab/vla-npu-dual/README.md), at `~490–545 ms` per SmolVLA chunk.

## Rebuilding & Recompiling the All-NPU Prefix

1. **On the workstation** (produces `siglip_vision_w8a16.onnx`, `smollm_prefix_w8a16.onnx`, `prefix_host_weights.npz` and runs Hard Gates 1 & 2):

   ```bash
   python so101_board/tools/build_prefix_htp.py --out-dir <staging_dir>
   ```

2. **Push artifacts to VENTUNO Q** (`/home/arduino/smolvla_so101_models/smolvla_prefix_npu/`) and compile strict-HTP QNN context binaries on-device:

   ```bash
   /home/arduino/onnx-qnn-experiment/venv/bin/python /home/arduino/smolvla_so101/compile_prefix_npu_board.py \
     --npu-dir /home/arduino/smolvla_so101_models/smolvla_prefix_npu \
     --core-dir /home/arduino/smolvla_so101_models/smolvla_w8a16
   ```

## Tests

```bash
python3 -m pytest so101_board/tests -v
```
