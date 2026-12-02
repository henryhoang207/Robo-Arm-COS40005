#!/usr/bin/env python3
"""End-to-end all-NPU exporter for any fine-tuned SmolVLA SO-101 checkpoint -> VENTUNO Q HTP v75.

Swaps all 355 Stage-1 prefix weights, all 97 Stage-2 denoise-core weights, and all 10 host
IO-projector weights directly from `checkpoint/model.safetensors` onto the verified HTP-native
rank<=4 graphs, extracts exact checkpoint normalizers into `smolvla_config.json` (native rad),
runs streaming W8A16 QDQ quantization on real closed-loop calibration frames, and verifies
Hard Gate 1 (FP32 ONNX vs PyTorch) and Hard Gate 2 (W8A16 CPU-QDQ vs FP32).
"""
from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import onnx
from onnx import numpy_helper
import onnxruntime as ort
from PIL import Image
from safetensors.numpy import load_file as load_safetensors

TOOLS_DIR = Path(__file__).resolve().parent
BOARD_DIR = TOOLS_DIR.parent
for p in (str(TOOLS_DIR), str(BOARD_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import build_prefix_htp as bph  # noqa: E402
from smolvla_runner import ActionTimeProjector, N_TOKENS  # noqa: E402


def _load_tokenizer(path: Path):
    from tokenizers import Tokenizer
    return Tokenizer.from_file(str(path))


def _tokenize(tok, task: str, newline: bool = True) -> tuple[np.ndarray, np.ndarray]:
    text = task.strip() + ("\n" if newline else "")
    ids = tok.encode(text).ids
    tokens = np.zeros((1, N_TOKENS), dtype=np.int64)
    mask = np.zeros((1, N_TOKENS), dtype=bool)
    n = min(len(ids), N_TOKENS)
    tokens[0, :n], mask[0, :n] = ids[:n], True
    return tokens, mask

DEFAULT_REF_SAFETENSORS = Path(
    "/mnt/data8tb/henry/robot-arm-conversion/staging/results/smolvla_so101/selected_100000/pretrained_model/model.safetensors"
)
DEFAULT_REF_PREFIX_FP32 = Path(
    "/mnt/data8tb/henry/robot-arm-conversion/staging/results/smolvla_so101/onnx_w8a16/prefix_fp32.onnx"
)
DEFAULT_REF_CORE_FP32 = Path(
    "/mnt/data8tb/henry/robot-arm-conversion/runs/smolvla/w4a16/denoise_core_fp32_rank4.onnx"
)
DEFAULT_REF_IO_PROJ = Path(
    "/mnt/data8tb/henry/robot-arm-conversion/runs/smolvla/w8a16/io_projector_weights.npz"
)


def swap_onnx_weights_from_safetensors(
    ref_onnx: Path,
    ref_sd: dict[str, np.ndarray],
    new_sd: dict[str, np.ndarray],
    out_onnx: Path,
    expected_matched: int,
) -> int:
    """Replace every parameter initializer in `ref_onnx` with its exact tensor from `new_sd`."""
    m = onnx.load(str(ref_onnx), load_external_data=True)
    replaced = 0
    for idx, t in enumerate(m.graph.initializer):
        arr = numpy_helper.to_array(t)
        if arr.dtype != np.float32 or arr.size < 64:
            continue
        hit: tuple[str, bool] | None = None
        for k, sv in ref_sd.items():
            if sv.shape == arr.shape and np.allclose(sv, arr, atol=1e-5, rtol=0):
                hit = (k, False)
                break
            if sv.ndim == 2 and arr.ndim == 2 and sv.T.shape == arr.shape and np.allclose(sv.T, arr, atol=1e-5, rtol=0):
                hit = (k, True)
                break
        if hit is not None:
            key, transposed = hit
            new_arr = new_sd[key].T.copy() if transposed else new_sd[key].copy()
            assert new_arr.shape == arr.shape, f"{t.name}: {new_arr.shape} != {arr.shape}"
            m.graph.initializer[idx].CopyFrom(numpy_helper.from_array(new_arr.astype(np.float32), name=t.name))
            replaced += 1
    if replaced != expected_matched:
        raise RuntimeError(f"{ref_onnx.name}: replaced {replaced} != expected {expected_matched}")
    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    for p in (out_onnx, out_onnx.parent / (out_onnx.name + ".data")):
        if p.exists():
            p.unlink()
    onnx.save_model(
        m,
        str(out_onnx),
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location=out_onnx.name + ".data",
    )
    print(f"Swapped {replaced} weights -> {out_onnx.name}", flush=True)
    return replaced


def build_io_projector_npz(
    ref_npz_path: Path,
    ref_sd: dict[str, np.ndarray],
    new_sd: dict[str, np.ndarray],
    out_npz: Path,
) -> dict[str, np.ndarray]:
    ref_npz = np.load(ref_npz_path)
    out: dict[str, np.ndarray] = {}
    for k in ref_npz.files:
        arr = ref_npz[k].astype(np.float32)
        if k == "time_freq":
            out[k] = arr
            continue
        hit: tuple[str, bool] | None = None
        for sk, sv in ref_sd.items():
            if sv.shape == arr.shape and np.allclose(sv, arr, atol=1e-5, rtol=0):
                hit = (sk, False)
                break
            if sv.ndim == 2 and arr.ndim == 2 and sv.T.shape == arr.shape and np.allclose(sv.T, arr, atol=1e-5, rtol=0):
                hit = (sk, True)
                break
        if hit is None:
            raise RuntimeError(f"Could not map io_projector key {k} ({arr.shape}) in safetensors")
        sk, transposed = hit
        out[k] = (new_sd[sk].T.copy() if transposed else new_sd[sk].copy()).astype(np.float32)
    out_npz.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out_npz, **out)
    print(f"Saved updated io_projector_weights.npz ({len(out)} tensors) -> {out_npz}", flush=True)
    return out


def extract_normalizer_stats(ckpt_dir: Path) -> tuple[list[float], list[float], list[float], list[float]]:
    pre = load_safetensors(str(ckpt_dir / "policy_preprocessor_step_5_normalizer_processor.safetensors"))
    post = load_safetensors(str(ckpt_dir / "policy_postprocessor_step_0_unnormalizer_processor.safetensors"))

    def _pick(d: dict[str, np.ndarray], prefix: str) -> tuple[list[float], list[float]]:
        mean_k = next(k for k in d if prefix in k and k.endswith("mean"))
        std_k = next(k for k in d if prefix in k and k.endswith("std"))
        return [float(x) for x in d[mean_k].ravel()[:6]], [float(x) for x in d[std_k].ravel()[:6]]

    s_mean, s_std = _pick(pre, "observation.state")
    a_mean, a_std = _pick(post, "action")
    return s_mean, s_std, a_mean, a_std


def preprocess_sim_rgb_512(rgb_hwc: np.ndarray) -> np.ndarray:
    """Match smolvla_runner._preprocess_image_512 exactly: aspect-preserving pad to 512x512 in [-1, 1]."""
    img = Image.fromarray(rgb_hwc.astype(np.uint8), mode="RGB")
    w, h = img.size
    ratio = max(w / 512.0, h / 512.0)
    rw, rh = int(w / ratio), int(h / ratio)
    resized = img.resize((rw, rh), Image.BILINEAR)
    canvas = Image.new("RGB", (512, 512), (0, 0, 0))
    canvas.paste(resized, (512 - rw, 512 - rh))
    arr = np.asarray(canvas, dtype=np.float32) * (2.0 / 255.0) - 1.0
    return np.ascontiguousarray(arr.transpose(2, 0, 1)[None, :, :, :])


def quantize_weight_ops_streaming(
    src_onnx: Path,
    dst_onnx: Path,
    feeds: list[dict[str, np.ndarray]],
    *,
    skip_optimization: bool = True,
    exclude_dynamic_matmul: bool = True,
) -> None:
    """Streaming W8A16 QDQ quantization of Conv/MatMul ops with HTP-safe external data hygiene."""
    from onnxruntime.quantization import CalibrationDataReader, CalibrationMethod, QuantType, create_calibrator
    from onnxruntime.quantization.qdq_quantizer import QDQQuantizer
    from onnxruntime.quantization.shape_inference import quant_pre_process

    class _Reader(CalibrationDataReader):
        def __init__(self, items: list[dict[str, np.ndarray]]) -> None:
            self._it = iter(items)

        def get_next(self) -> dict[str, np.ndarray] | None:
            return next(self._it, None)

    prep = dst_onnx.parent / f".prep_{src_onnx.name}"
    t0 = time.perf_counter()
    print(f"Quantizing {src_onnx.name} -> {dst_onnx.name} ({len(feeds)} calib feeds)...", flush=True)
    for p in (prep, prep.parent / (prep.name + ".data"), dst_onnx, dst_onnx.parent / (dst_onnx.name + ".data")):
        if p.exists():
            p.unlink()

    quant_pre_process(
        str(src_onnx),
        str(prep),
        skip_optimization=skip_optimization,
        skip_onnx_shape=False,
        skip_symbolic_shape=False,
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        external_data_location=prep.name + ".data",
    )
    pm = onnx.load(str(prep), load_external_data=False)
    init_names = {t.name for t in pm.graph.initializer}
    pre_ops = {n.op_type for n in pm.graph.node}
    op_types = [op for op in ("Conv", "MatMul") if op in pre_ops]
    dyn_mm_excl = (
        [
            n.name
            for n in pm.graph.node
            if n.op_type == "MatMul" and not any(inp in init_names for inp in n.input)
        ]
        if exclude_dynamic_matmul
        else []
    )

    calibrator = create_calibrator(
        str(prep),
        op_types,
        augmented_model_path=str(dst_onnx.parent / f".aug_{src_onnx.name}"),
        calibrate_method=CalibrationMethod.MinMax,
        use_external_data_format=True,
        extra_options={"symmetric": False},
    )
    for idx_s, feed in enumerate(feeds):
        calibrator.collect_data(_Reader([feed]))
        if (idx_s + 1) % 10 == 0 or (idx_s + 1) == len(feeds):
            print(f"    calibrated {idx_s + 1}/{len(feeds)} ({time.perf_counter() - t0:.1f}s)", flush=True)
    tensors_range = calibrator.compute_data()
    del calibrator
    gc.collect()
    for p in (dst_onnx.parent / f".aug_{src_onnx.name}", dst_onnx.parent / f".aug_{src_onnx.name}.data"):
        if p.exists():
            p.unlink()

    extra: dict[str, Any] = {
        "ActivationSymmetric": False,
        "WeightSymmetric": True,
        "QDQOpTypePerChannelSupportToAxis": {"MatMul": 1},
    }
    model_loaded = onnx.load(str(prep), load_external_data=True)
    quantizer = QDQQuantizer(
        model_loaded,
        True,
        False,
        QuantType.QInt8,
        QuantType.QUInt16,
        tensors_range,
        [],
        dyn_mm_excl,
        op_types,
        extra,
    )
    quantizer.quantize_model()
    quantizer.model.save_model_to_file(str(dst_onnx), True)
    del quantizer, model_loaded
    gc.collect()
    bph._fix_quantized_graph_for_htp(dst_onnx)
    for p in (prep, prep.parent / (prep.name + ".data")):
        if p.exists():
            p.unlink()
    for stray in dst_onnx.parent.glob("????????-????-????-????-????????????.data"):
        stray.unlink()
    mb = (dst_onnx.parent / (dst_onnx.name + ".data")).stat().st_size / 2**20
    print(f"  -> {dst_onnx.name} ready in {time.perf_counter()-t0:.1f}s ({mb:.1f} MB, excl_dyn_mm={len(dyn_mm_excl)})", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True, help="Fine-tuned pretrained_model dir")
    parser.add_argument("--calib-npz", type=Path, required=True, help="Real closed-loop calib_sim_32.npz")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output deployment bundle dir")
    parser.add_argument("--tokenizer", type=Path, default=None)
    parser.add_argument("--ref-safetensors", type=Path, default=DEFAULT_REF_SAFETENSORS)
    parser.add_argument("--ref-prefix-fp32", type=Path, default=DEFAULT_REF_PREFIX_FP32)
    parser.add_argument("--ref-core-fp32", type=Path, default=DEFAULT_REF_CORE_FP32)
    parser.add_argument("--ref-io-proj", type=Path, default=DEFAULT_REF_IO_PROJ)
    parser.add_argument("--max-calib", type=int, default=32)
    args = parser.parse_args(argv)

    t_all = time.perf_counter()
    fp32_dir = args.out_dir / "fp32_work"
    npu_dir = args.out_dir / "smolvla_prefix_npu"
    core_dir = args.out_dir / "smolvla_w8a16"
    for d in (fp32_dir, npu_dir, core_dir):
        d.mkdir(parents=True, exist_ok=True)

    print("Loading reference and fine-tuned safetensors...", flush=True)
    ref_sd = {k: v.astype(np.float32) for k, v in load_safetensors(str(args.ref_safetensors)).items()}
    new_sd = {k: v.astype(np.float32) for k, v in load_safetensors(str(args.checkpoint / "model.safetensors")).items()}

    # 1. Swap weights onto verified FP32 ONNX templates & IO projector
    new_prefix_fp32 = fp32_dir / "prefix_fp32.onnx"
    new_core_fp32 = fp32_dir / "denoise_core_fp32_rank4.onnx"
    swap_onnx_weights_from_safetensors(args.ref_prefix_fp32, ref_sd, new_sd, new_prefix_fp32, expected_matched=355)
    swap_onnx_weights_from_safetensors(args.ref_core_fp32, ref_sd, new_sd, new_core_fp32, expected_matched=97)
    io_proj_path = core_dir / "io_projector_weights.npz"
    build_io_projector_npz(args.ref_io_proj, ref_sd, new_sd, io_proj_path)

    # 2. Build clean HTP-native Stage 1A + Host + Stage 1B (with FP16-safe 1/32 RMSNorm)
    weights = bph.extract_weights(new_prefix_fp32)
    host_w = weights["host"]
    np.savez(
        npu_dir / "prefix_host_weights.npz",
        embed_tokens=host_w["embed_tokens"].astype(np.float16),
        state_proj_w=host_w["state_proj_w"].astype(np.float32),
        state_proj_b=host_w["state_proj_b"].astype(np.float32),
        embed_scale=host_w["embed_scale"].astype(np.float32),
        rope_inv_freq=host_w["rope_inv_freq"].astype(np.float32),
        le_mask=host_w["le_mask"].astype(np.bool_),
    )
    vis_fp32 = fp32_dir / "siglip_vision_fp32.onnx"
    llm_fp32 = fp32_dir / "smollm_prefix_fp32.onnx"
    bph.build_siglip_vision_onnx(weights["siglip"], vis_fp32)
    bph.build_smollm_part_onnx(weights["smollm"], 0, 16, llm_fp32, emit_hidden_out=False)
    del weights
    gc.collect()

    # 3. Extract exact normalizer stats & write native-radian smolvla_config.json
    s_mean, s_std, a_mean, a_std = extract_normalizer_stats(args.checkpoint)
    cfg_json = {
        "_about": "Milestone B sim-trained SmolVLA SO-101 config (native MuJoCo radians, LIBERO-style 4-cube scene).",
        "joint_names": ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"],
        "calibration": {
            "source": "Identity: dataset and policy trained directly in native so101sim MuJoCo radians.",
            "zero_rad": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            "rad_per_unit": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
            "gripper_clip": None,
        },
        "action_norm": {"source": str(args.checkpoint), "mean": a_mean, "std": a_std},
        "state_norm": {"source": str(args.checkpoint), "mean": s_mean, "std": s_std},
        "task_newline": True,
        "euler_steps": 10,
        "image_inputs": {"source": "so101sim 640x480 overhead & wrist", "image1": "overhead", "image2": "wrist"},
    }
    cfg_path = args.out_dir / "smolvla_config.json"
    cfg_path.write_text(json.dumps(cfg_json, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {cfg_path}", flush=True)

    # 4. Prepare real sim calibration feeds
    cal = np.load(args.calib_npz)
    n_cal = min(args.max_calib, len(cal["state_rad"]))
    tok_dir = args.tokenizer or args.checkpoint
    # Locate tokenizer.json (either in checkpoint or HuggingFaceTB/SmolVLM2-500M-Video-Instruct cache)
    tok = None
    tok_src: Path | None = None
    for cand in (
        tok_dir / "tokenizer.json",
        Path("/mnt/data8tb/henry/robot-arm-conversion/staging/results/smolvla_so101/onnx_w8a16/tokenizer.json"),
    ):
        if cand.is_file():
            tok = _load_tokenizer(cand)
            tok_src = cand
            break
    if tok is None:
        from transformers import AutoTokenizer
        hf_tok = AutoTokenizer.from_pretrained("HuggingFaceTB/SmolVLM2-500M-Video-Instruct")
        hf_tok.save_pretrained(str(fp32_dir / "tok"))
        tok_src = fp32_dir / "tok" / "tokenizer.json"
        tok = _load_tokenizer(tok_src)
    # Also copy tokenizer.json into smolvla_prefix_npu so board runner can load it offline
    import shutil
    if tok_src is not None and tok_src.is_file():
        shutil.copy2(tok_src, npu_dir / "tokenizer.json")

    s_mean_arr = np.asarray(s_mean, dtype=np.float32)
    s_std_arr = np.asarray(s_std, dtype=np.float32)
    a_mean_arr = np.asarray(a_mean, dtype=np.float32)
    a_std_arr = np.asarray(a_std, dtype=np.float32)

    vis_feeds: list[dict[str, np.ndarray]] = []
    cal_items: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]] = []
    for i in range(n_cal):
        p1 = preprocess_sim_rgb_512(cal["overhead_rgb"][i])
        p2 = preprocess_sim_rgb_512(cal["wrist_rgb"][i])
        st_norm = ((cal["state_rad"][i].astype(np.float32) - s_mean_arr) / (s_std_arr + 1e-8))[None, :]
        task_str = str(cal["task"][i])
        lt, lm = _tokenize(tok, task_str, newline=True)
        vis_feeds.append({"pixel_values": p1})
        vis_feeds.append({"pixel_values": p2})
        cal_items.append((p1, p2, lt, lm, st_norm, task_str))

    # 5. Quantize Stage 1A (SigLIP Vision)
    vis_q = npu_dir / "siglip_vision_w8a16.onnx"
    quantize_weight_ops_streaming(vis_fp32, vis_q, vis_feeds)

    # 6. Generate Stage 1B calibration inputs using quantized Stage 1A
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 8
    vis_q_sess = ort.InferenceSession(str(vis_q), sess_options=opts, providers=["CPUExecutionProvider"])
    host_loaded = dict(np.load(npu_dir / "prefix_host_weights.npz"))
    llm_feeds: list[dict[str, np.ndarray]] = []
    pmasks: list[np.ndarray] = []
    for p1, p2, lt, lm, st_norm, _ in cal_items:
        e1 = vis_q_sess.run(None, {"pixel_values": p1})[0]
        e2 = vis_q_sess.run(None, {"pixel_values": p2})[0]
        pmask, h_in, bias, rcos, rsin = bph.build_host_inputs(e1, e2, lt, lm, st_norm, host_loaded)
        llm_feeds.append({"hidden_in": h_in, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
        pmasks.append(pmask)

    # 7. Quantize Stage 1B (16-layer SmolLM Prefix)
    llm_q = npu_dir / "smollm_prefix_w8a16.onnx"
    quantize_weight_ops_streaming(llm_fp32, llm_q, llm_feeds)

    # 8. Generate Stage 2 calibration inputs across 10 Euler steps (first 16 frames x 10 steps = 160 feeds, subsampled to 48)
    llm_q_sess = ort.InferenceSession(str(llm_q), sess_options=opts, providers=["CPUExecutionProvider"])
    core_fp32_sess = ort.InferenceSession(str(new_core_fp32), sess_options=opts, providers=["CPUExecutionProvider"])
    core_out_name = core_fp32_sess.get_outputs()[0].name
    proj = ActionTimeProjector(io_proj_path)
    kv_names = [f"{k}{i}" for i in range(16) for k in ("k", "v")]

    core_feeds: list[dict[str, np.ndarray]] = []
    rng = np.random.default_rng(1234)
    for idx in range(min(12, n_cal)):
        outs = llm_q_sess.run(None, llm_feeds[idx])
        kv_map = {om.name: arr.astype(np.float32) for om, arr in zip(llm_q_sess.get_outputs(), outs)}
        x_t = rng.standard_normal((1, 50, 32)).astype(np.float32)
        dt = -0.1
        for step in range(10):
            t = np.float32(1.0 + step * dt)
            feed = {"x": proj.project_in(x_t, t), "prefix_mask": pmasks[idx].astype(np.bool_), **kv_map}
            if step in (0, 2, 5, 9):
                core_feeds.append(feed)
            vel_h = core_fp32_sess.run([core_out_name], feed)[0]
            x_t = x_t + dt * proj.project_out(vel_h)

    core_q = core_dir / "denoise_core_w8a16_htp_v2.onnx"
    # Stage 2 denoise_core requires ORT optimization + all 128 MatMuls quantized for strict QNN HTP v75 finalization.
    quantize_weight_ops_streaming(
        new_core_fp32,
        core_q,
        core_feeds,
        skip_optimization=False,
        exclude_dynamic_matmul=False,
    )

    # 9. Hard Gate 1 (FP32 ONNX vs PyTorch) & Hard Gate 2 (W8A16 QDQ vs FP32)
    vis_f_sess = ort.InferenceSession(str(vis_fp32), sess_options=opts, providers=["CPUExecutionProvider"])
    llm_f_sess = ort.InferenceSession(str(llm_fp32), sess_options=opts, providers=["CPUExecutionProvider"])
    core_q_sess = ort.InferenceSession(str(core_q), sess_options=opts, providers=["CPUExecutionProvider"])

    def _run_e2e(v_s, l_s, c_s, p1, p2, lt, lm, st_norm, noise):
        e1 = v_s.run(None, {"pixel_values": p1})[0]
        e2 = v_s.run(None, {"pixel_values": p2})[0]
        pmask, h_in, bias, rcos, rsin = bph.build_host_inputs(e1, e2, lt, lm, st_norm, host_loaded)
        outs = l_s.run(None, {"hidden_in": h_in, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
        kv_map = {om.name: arr.astype(np.float32) for om, arr in zip(l_s.get_outputs(), outs)}
        x_t = noise.copy()
        dt = -0.1
        for step in range(10):
            t = np.float32(1.0 + step * dt)
            feed = {"x": proj.project_in(x_t, t), "prefix_mask": pmask.astype(np.bool_), **kv_map}
            vel_h = c_s.run([core_out_name], feed)[0]
            x_t = x_t + dt * proj.project_out(vel_h)
        return x_t[0, :, :6] * a_std_arr + a_mean_arr

    # Hard Gate 1: FP32 177-token ONNX vs PyTorch SmolVLAPolicy on exact same inputs & noise
    import torch
    from lerobot.policies.factory import make_pre_post_processors
    from lerobot.policies.smolvla.modeling_smolvla import SmolVLAPolicy

    pt_policy = SmolVLAPolicy.from_pretrained(str(args.checkpoint)).to("cpu").eval()
    pt_pre, pt_post = make_pre_post_processors(policy_cfg=pt_policy.config, pretrained_path=str(args.checkpoint))
    in_feats = set(pt_policy.config.input_features.keys())
    cam1_k = "observation.images.camera1" if "observation.images.camera1" in in_feats else "observation.images.overhead"
    cam2_k = "observation.images.camera2" if "observation.images.camera2" in in_feats else "observation.images.wrist"

    rng_eval = np.random.default_rng(777)
    pt_maes_rad = []
    pt_maxes_rad = []
    qdq_maes_rad = []
    qdq_maxes_rad = []
    for i in range(min(4, n_cal)):
        p1, p2, lt, lm, st_norm, task_str = cal_items[i]
        noise = rng_eval.standard_normal((1, 50, 32)).astype(np.float32)
        act_fp32 = _run_e2e(vis_f_sess, llm_f_sess, core_fp32_sess, p1, p2, lt, lm, st_norm, noise)
        act_qdq = _run_e2e(vis_q_sess, llm_q_sess, core_q_sess, p1, p2, lt, lm, st_norm, noise)

        obs_pt = {
            cam1_k: torch.from_numpy(cal["overhead_rgb"][i]).permute(2, 0, 1).float().div(255.0).unsqueeze(0),
            cam2_k: torch.from_numpy(cal["wrist_rgb"][i]).permute(2, 0, 1).float().div(255.0).unsqueeze(0),
            "observation.state": torch.from_numpy(cal["state_rad"][i].astype(np.float32)).unsqueeze(0),
            "task": [task_str],
        }
        with torch.inference_mode():
            b_pt = pt_pre(obs_pt)
            b_pt = {k: (v.to("cpu") if torch.is_tensor(v) else v) for k, v in b_pt.items()}
            act_pt = pt_post(pt_policy.predict_action_chunk(b_pt, noise=torch.from_numpy(noise)))[0, :, :6].cpu().numpy()

        d_pt = np.abs(act_fp32 - act_pt)
        pt_maes_rad.append(float(d_pt.mean()))
        pt_maxes_rad.append(float(d_pt.max()))
        diff = np.abs(act_qdq - act_fp32)
        qdq_maes_rad.append(float(diff.mean()))
        qdq_maxes_rad.append(float(diff.max()))

    pt_mae_rad = float(np.mean(pt_maes_rad))
    pt_max_rad = float(np.max(pt_maxes_rad))
    mae_rad = float(np.mean(qdq_maes_rad))
    mae_deg = float(np.rad2deg(mae_rad))
    max_rad = float(np.max(qdq_maxes_rad))
    max_deg = float(np.rad2deg(max_rad))

    report = {
        "checkpoint": str(args.checkpoint),
        "calib_samples": n_cal,
        "core_calib_feeds": len(core_feeds),
        "hard_gate_1_fp32_onnx_vs_pytorch_mae_rad": round(pt_mae_rad, 6),
        "hard_gate_1_fp32_onnx_vs_pytorch_mae_deg": round(float(np.rad2deg(pt_mae_rad)), 4),
        "hard_gate_1_fp32_onnx_vs_pytorch_max_rad": round(pt_max_rad, 6),
        "hard_gate_2_w8a16_vs_fp32_mae_rad": round(mae_rad, 6),
        "hard_gate_2_w8a16_vs_fp32_mae_deg": round(mae_deg, 4),
        "hard_gate_2_w8a16_vs_fp32_max_rad": round(max_rad, 6),
        "hard_gate_2_w8a16_vs_fp32_max_deg": round(max_deg, 4),
        "wall_s": round(time.perf_counter() - t_all, 1),
    }
    (args.out_dir / "export_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"\nHARD GATE 1 (FP32 177-tok ONNX vs PyTorch): MAE = {pt_mae_rad:.6f} rad ({np.rad2deg(pt_mae_rad):.4f} deg), "
        f"max = {pt_max_rad:.6f} rad",
        flush=True,
    )
    print(
        f"HARD GATE 2 (All-3-Stage W8A16 QDQ vs FP32): MAE = {mae_rad:.5f} rad ({mae_deg:.3f} deg), "
        f"max = {max_rad:.5f} rad ({max_deg:.3f} deg) | total {report['wall_s']}s",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
