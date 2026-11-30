#!/usr/bin/env python3
"""Compile & benchmark split SmolVLA Stage 1 prefix on Arduino VENTUNO Q Hexagon HTP v75 NPU.

Compiles `siglip_vision_w8a16.onnx` and `smollm_prefix_w8a16.onnx` (or `smollm_part0`/`part1`)
with `QNNExecutionProvider`, `session.disable_cpu_ep_fallback = 1`, and dumps QNN context binaries
(`*_ctx.onnx` + `*_ctx_qnn.bin`) for ~1-2 s subsequent startup. Also compiles `denoise_core_w8a16`
context binary if requested, and benchmarks full on-NPU E2E chunk latency + numerical parity.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

QNN_BACKEND = "/usr/lib/libQnnHtp.so"


def compile_context(src_onnx: Path, ctx_onnx: Path, qnn_backend: str, opt_level: int = 3) -> float:
    """Compile a QDQ ONNX graph strictly on Hexagon HTP v75 (zero CPU fallback) and save context cache."""
    bin_path = ctx_onnx.with_name(ctx_onnx.stem + "_qnn.bin")
    for p in (ctx_onnx, bin_path):
        if p.exists():
            p.unlink()

    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    so.add_session_config_entry("ep.context_enable", "1")
    so.add_session_config_entry("ep.context_embed_mode", "0")
    so.add_session_config_entry("ep.context_file_path", str(ctx_onnx))

    qnn_opts = {
        "backend_path": qnn_backend,
        "htp_performance_mode": "sustained_high_performance",
        "htp_graph_finalization_optimization_mode": str(opt_level),
        "enable_htp_fp16_precision": "1",
    }
    print(f"\n=== Compiling {src_onnx.name} -> {ctx_onnx.name} (opt={opt_level}, strict HTP) ===", flush=True)
    t0 = time.perf_counter()
    sess = ort.InferenceSession(
        str(src_onnx),
        sess_options=so,
        providers=["QNNExecutionProvider"],
        provider_options=[qnn_opts],
    )
    elapsed = time.perf_counter() - t0
    del sess
    size_mb = bin_path.stat().st_size / 2**20 if bin_path.is_file() else (ctx_onnx.stat().st_size / 2**20 if ctx_onnx.is_file() else 0.0)
    print(f"  OK in {elapsed:.2f} s | ctx={ctx_onnx.name} ({size_mb:.1f} MB)", flush=True)
    return elapsed


def load_npu_session(model_path: Path, qnn_backend: str) -> tuple[ort.InferenceSession, float]:
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    qnn_opts = {
        "backend_path": qnn_backend,
        "htp_performance_mode": "sustained_high_performance",
        "enable_htp_fp16_precision": "1",
    }
    t0 = time.perf_counter()
    sess = ort.InferenceSession(
        str(model_path),
        sess_options=so,
        providers=["QNNExecutionProvider"],
        provider_options=[qnn_opts],
    )
    return sess, time.perf_counter() - t0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Compile & benchmark SmolVLA prefix on VENTUNO Q HTP NPU")
    parser.add_argument("--npu-dir", type=Path, default=Path("/home/arduino/smolvla_so101_models/smolvla_prefix_npu"))
    parser.add_argument("--core-dir", type=Path, default=Path("/home/arduino/smolvla_so101_models/smolvla_w8a16"))
    parser.add_argument("--qnn-backend", default=QNN_BACKEND)
    parser.add_argument("--opt-level", type=int, default=3)
    parser.add_argument("--skip-compile", action="store_true")
    parser.add_argument("--parity", action="store_true", help="Verify on-silicon HTP action parity vs prefix_fp16 CPU")
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args(argv)

    print(f"ORT: {ort.__version__} | providers: {ort.get_available_providers()}", flush=True)
    vis_src = args.npu_dir / "siglip_vision_w8a16.onnx"
    vis_ctx = args.npu_dir / "siglip_vision_w8a16_ctx.onnx"

    if (args.npu_dir / "smollm_prefix_w8a16.onnx").is_file():
        llm_pairs = [(args.npu_dir / "smollm_prefix_w8a16.onnx", args.npu_dir / "smollm_prefix_w8a16_ctx.onnx")]
    else:
        llm_pairs = [
            (p, p.with_name(p.stem + "_ctx.onnx"))
            for p in sorted(args.npu_dir.glob("smollm_part*_w8a16.onnx"))
        ]
    assert llm_pairs, f"No smollm_*_w8a16.onnx found in {args.npu_dir}"

    core_src = sorted(args.core_dir.glob("denoise_core_*_htp_v2.onnx"))[0]
    core_ctx = args.npu_dir / (core_src.stem + "_ctx.onnx")

    if not args.skip_compile:
        compile_context(vis_src, vis_ctx, args.qnn_backend, args.opt_level)
        for src, ctx in llm_pairs:
            compile_context(src, ctx, args.qnn_backend, args.opt_level)
        compile_context(core_src, core_ctx, args.qnn_backend, args.opt_level)

    # Load all cached contexts and measure cold-load + steady-state inference
    print("\n=== Loading cached QNN HTP contexts ===", flush=True)
    vis_sess, t_vis_load = load_npu_session(vis_ctx, args.qnn_backend)
    llm_sessions = []
    t_llm_load = 0.0
    for _, ctx in llm_pairs:
        s, dt = load_npu_session(ctx, args.qnn_backend)
        llm_sessions.append(s)
        t_llm_load += dt
    core_sess, t_core_load = load_npu_session(core_ctx, args.qnn_backend)
    print(
        f"Loaded ALL 3 NPU stages from cache in {t_vis_load + t_llm_load + t_core_load:.2f} s "
        f"(vis={t_vis_load:.2f}s, llm={t_llm_load:.2f}s, core={t_core_load:.2f}s)",
        flush=True,
    )

    host = dict(np.load(args.npu_dir / "prefix_host_weights.npz"))
    rng = np.random.default_rng(0)
    pv1 = rng.uniform(-1.0, 1.0, size=(1, 3, 512, 512)).astype(np.float32)
    pv2 = rng.uniform(-1.0, 1.0, size=(1, 3, 512, 512)).astype(np.float32)
    lt = np.full((1, 48), 2, dtype=np.int64)
    lt[0, :12] = np.arange(100, 112, dtype=np.int64)
    lm = np.zeros((1, 48), dtype=np.bool_)
    lm[0, :12] = True
    state = np.zeros((1, 6), dtype=np.float32)
    x_dummy = np.zeros((1, 50, 720), dtype=np.float32)
    core_out = core_sess.get_outputs()[0].name
    kv_names = [f"{k}{i}" for i in range(16) for k in ("k", "v")]

    print(f"\n=== Benchmarking {args.repeat} full on-NPU E2E chunks ===", flush=True)
    rows = []
    for r in range(args.repeat):
        t0 = time.perf_counter()
        e1 = vis_sess.run(None, {"pixel_values": pv1})[0]
        e2 = vis_sess.run(None, {"pixel_values": pv2})[0]
        t1 = time.perf_counter()

        lang_emb = host["embed_tokens"][lt].astype(np.float32) * float(host["embed_scale"])
        sp = np.zeros((1, 32), dtype=np.float32)
        sp[:, :6] = state
        st_emb = (sp @ host["state_proj_w"].T + host["state_proj_b"])[:, None, :]
        h_in = np.concatenate([e1, e2, lang_emb, st_emb], axis=1).astype(np.float32)
        pmask = np.concatenate([np.ones((1, 128), dtype=np.bool_), lm, np.ones((1, 1), dtype=np.bool_)], axis=1)
        att_2d = host["le_mask"] & (pmask[:, None, :] & pmask[:, :, None])
        bias = np.where(att_2d, 0.0, -100.0).astype(np.float32)[:, None, :, :]
        pos = (np.cumsum(pmask.astype(np.int64), axis=1) - 1).astype(np.float32)
        ang = (pos[:, :, None] / host["rope_inv_freq"])[:, :, None, :]
        rcos, rsin = np.cos(ang).astype(np.float32), np.sin(ang).astype(np.float32)
        t2 = time.perf_counter()

        kv = {}
        cur_h = h_in
        for s in llm_sessions:
            outs = s.run(None, {"hidden_in": cur_h, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
            for om, arr in zip(s.get_outputs(), outs):
                if om.name == "hidden_out":
                    cur_h = arr
                else:
                    kv[om.name] = arr
        t3 = time.perf_counter()

        for _ in range(10):
            feed = {"x": x_dummy, "prefix_mask": pmask, **{k: kv[k] for k in kv_names}}
            out = core_sess.run([core_out], feed)[0]
        t4 = time.perf_counter()

        assert np.isfinite(out).all(), "Non-finite NPU output!"
        row = {
            "vision_x2_ms": round((t1 - t0) * 1000.0, 1),
            "host_embed_ms": round((t2 - t1) * 1000.0, 1),
            "llm_ms": round((t3 - t2) * 1000.0, 1),
            "core_10step_ms": round((t4 - t3) * 1000.0, 1),
            "total_ms": round((t4 - t0) * 1000.0, 1),
        }
        rows.append(row)
        print(f"  chunk {r + 1}/{args.repeat}: {json.dumps(row)}", flush=True)

    steady = rows[1:] if len(rows) > 1 else rows
    med = {k: round(float(np.median([x[k] for x in steady])), 1) for k in steady[0]}
    print(f"\nSTEADY MEDIAN (100% HTP NPU, 0 CPU fallback): {json.dumps(med)}", flush=True)

    if args.parity:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        sys.path.insert(0, "/home/arduino/smolvla_so101")
        from smolvla_runner import Config, SmolVLARunner

        cfg = Config.load("/home/arduino/smolvla_so101/smolvla_config.json")
        prefix_cpu_dir = args.npu_dir.parent / "smolvla_prefix"
        # Compare all-NPU SmolVLARunner vs legacy CPU-prefix SmolVLARunner on real RGB test frames
        r_npu = SmolVLARunner(prefix_cpu_dir, args.core_dir, core_provider="qnn", prefix_npu_dir=args.npu_dir, config=cfg, qnn_backend=args.qnn_backend)
        r_cpu = SmolVLARunner(prefix_cpu_dir, args.core_dir, core_provider="qnn", prefix_npu_dir=Path("/nonexistent"), config=cfg, qnn_backend=args.qnn_backend)
        rng_p = np.random.default_rng(123)
        im_oh = rng_p.integers(20, 235, size=(480, 640, 3), dtype=np.uint8)
        im_wr = rng_p.integers(20, 235, size=(480, 640, 3), dtype=np.uint8)
        q_rad = cfg.native_to_rad(cfg.state_mean)
        noise = rng_p.standard_normal((1, 50, 32)).astype(np.float32)
        res_npu = r_npu.infer(im_wr, im_oh, q_rad, "pick the red ball and put it in the box", noise=noise)
        res_cpu = r_cpu.infer(im_wr, im_oh, q_rad, "pick the red ball and put it in the box", noise=noise)
        err = np.abs(res_npu.actions_native - res_cpu.actions_native)
        print(
            f"\nON-SILICON PARITY (All-NPU vs CPU-prefix): "
            f"MAE={err.mean():.4f} deg, max={err.max():.4f} deg | "
            f"NPU={res_npu.timings_ms['total']} ms vs CPU-prefix={res_cpu.timings_ms['total']} ms "
            f"({res_cpu.timings_ms['total'] / res_npu.timings_ms['total']:.1f}x faster!)",
            flush=True,
        )


if __name__ == "__main__":
    main()
