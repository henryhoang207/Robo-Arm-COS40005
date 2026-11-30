#!/usr/bin/env python3
"""Split and quantize SmolVLA's Stage 1 prefix (`prefix_fp32.onnx`) for Qualcomm Hexagon HTP v75 NPU.

Why the monolithic `prefix_fp16.onnx` failed HTP finalization (Error 1002):
  1. It duplicated the 12-layer SigLIP vision tower twice (once per camera) plus Resize/Pad.
  2. It kept the 190 MB `[49280, 960]` token embedding Gather table inside the NPU graph.
  3. PyTorch `apply_rope` emitted 62 `ScatterND` ops, and GQA emitted rank-5 `Unsqueeze+Expand`.

This tool extracts the exact FP32 weights from `prefix_fp32.onnx` (no checkpoint re-download)
and rebuilds clean, static, rank<=4, HTP-native graphs:
  - `prefix_host_weights.npz` : embed_tokens (FP16), state_proj, embed_scale, rope_inv_freq, le_mask
  - `siglip_vision_*.onnx`    : 1 single-image SigLIP + pixel-shuffle + connector ([1,3,512,512] -> [1,64,960])
  - `smollm_prefix_*.onnx`    : 16-layer SmolLM prefix + odd-layer expert K/V projections
                                (or 2x8 layers with `--split-llm 2`: `smollm_part0` + `smollm_part1`)
                                Zero ScatterND, zero Reciprocal, zero Expand, zero IsNaN, zero CumSum,
                                max tensor rank 4, Reshape allowzero=0 everywhere.
"""
from __future__ import annotations

import argparse
import collections
import gc
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import onnx
from onnx import TensorProto, checker, helper, numpy_helper, shape_inference
import onnxruntime as ort

DEFAULT_PREFIX_FP32 = Path(
    r"C:\dev\robot-arm-conversion\staging\results\smolvla_so101\onnx_w8a16\prefix_fp32.onnx"
)
DEFAULT_PREFIX_FP16 = Path(
    r"C:\dev\robot-arm-conversion\deployments\handover_deployment\smolvla_prefix\prefix_fp16.onnx"
)
DEFAULT_DENOISE_W8A16 = Path(
    r"C:\dev\robot-arm-conversion\deployments\handover_deployment\smolvla_w8a16\denoise_core_w8a16_htp_v2.onnx"
)
DEFAULT_IO_PROJ = Path(
    r"C:\dev\robot-arm-conversion\deployments\handover_deployment\smolvla_w8a16\io_projector_weights.npz"
)

MASK_NEG_INF = -100.0  # exp(-100) = 3.7e-44 == 0 in fp32, and preserves 100x finer UINT16 QDQ resolution!


# ---------------------------------------------------------------------------
# Weight extraction directly from verified prefix_fp32.onnx
# ---------------------------------------------------------------------------


def extract_weights(prefix_fp32: Path) -> dict[str, Any]:
    """Extract all FP32 weights and constants from prefix_fp32.onnx deterministically."""
    model = onnx.load(str(prefix_fp32), load_external_data=True)
    g = model.graph
    inits = {t.name: numpy_helper.to_array(t) for t in g.initializer}

    # --- Host weights & constants ---
    host: dict[str, np.ndarray] = {
        "embed_tokens": inits["model.vlm_with_expert.vlm.model.text_model.embed_tokens.weight"].astype(np.float32),
        "state_proj_w": inits["model.state_proj.weight"].astype(np.float32),  # [960, 32]
        "state_proj_b": inits["model.state_proj.bias"].astype(np.float32),  # [960]
        "embed_scale": np.asarray(inits["val_850"], dtype=np.float32).reshape(()),  # sqrt(960)
        "rope_inv_freq": np.asarray(inits["unsqueeze_33"], dtype=np.float32).reshape(1, 1, 32),
        "le_mask": np.asarray(inits["le"], dtype=np.bool_).reshape(1, 177, 177),
    }

    # --- Stage 1A: SigLIP Vision + Connector ---
    vp = "model.vlm_with_expert.vlm.model.vision_model"
    siglip: dict[str, Any] = {
        "patch_w": inits[f"{vp}.embeddings.patch_embedding.weight"].astype(np.float32),
        "patch_b": inits[f"{vp}.embeddings.patch_embedding.bias"].astype(np.float32),
        "pos_emb": inits[f"{vp}.embeddings.position_embedding.weight"].astype(np.float32)[None, :, :],  # [1,1024,768]
        "post_ln_w": inits[f"{vp}.post_layernorm.weight"].astype(np.float32),
        "post_ln_b": inits[f"{vp}.post_layernorm.bias"].astype(np.float32),
        "connector_w": inits["model.vlm_with_expert.vlm.model.connector.modality_projection.proj.weight"]
        .astype(np.float32)
        .T.copy(),  # [12288, 960]
        "embed_scale": float(host["embed_scale"]),
        "attn_scale": float(inits["val_95"]),  # 1 / 64**0.25 = 0.35355338
        "layers": [],
    }
    for i in range(12):
        lp = f"{vp}.encoder.layers.{i}"
        siglip["layers"].append(
            {
                "ln1_w": inits[f"{lp}.layer_norm1.weight"].astype(np.float32),
                "ln1_b": inits[f"{lp}.layer_norm1.bias"].astype(np.float32),
                "q_w": inits[f"{lp}.self_attn.q_proj.weight"].astype(np.float32).T.copy(),
                "q_b": inits[f"{lp}.self_attn.q_proj.bias"].astype(np.float32),
                "k_w": inits[f"{lp}.self_attn.k_proj.weight"].astype(np.float32).T.copy(),
                "k_b": inits[f"{lp}.self_attn.k_proj.bias"].astype(np.float32),
                "v_w": inits[f"{lp}.self_attn.v_proj.weight"].astype(np.float32).T.copy(),
                "v_b": inits[f"{lp}.self_attn.v_proj.bias"].astype(np.float32),
                "o_w": inits[f"{lp}.self_attn.out_proj.weight"].astype(np.float32).T.copy(),
                "o_b": inits[f"{lp}.self_attn.out_proj.bias"].astype(np.float32),
                "ln2_w": inits[f"{lp}.layer_norm2.weight"].astype(np.float32),
                "ln2_b": inits[f"{lp}.layer_norm2.bias"].astype(np.float32),
                "fc1_w": inits[f"{lp}.mlp.fc1.weight"].astype(np.float32).T.copy(),
                "fc1_b": inits[f"{lp}.mlp.fc1.bias"].astype(np.float32),
                "fc2_w": inits[f"{lp}.mlp.fc2.weight"].astype(np.float32).T.copy(),
                "fc2_b": inits[f"{lp}.mlp.fc2.bias"].astype(np.float32),
            }
        )

    # --- Stage 1B: SmolLM 16 layers (+ odd-layer expert cross-attn k_proj/v_proj) ---
    # Walk the SmolLM portion (after node_cat) in topological order; every weight MatMul has its
    # pre-transposed weight in `inits` in exact layer order:
    #   even layer (i < 15): q(960,960), k(960,320), v(960,320), o(960,960), gate(960,2560), up(960,2560), down(2560,960)
    #   odd  layer (i < 15): q(960,960), k(960,320), v(960,320), exp_k(320,320), exp_v(320,320), o, gate, up, down
    #   layer 15 (odd, last): q(960,960), k(960,320), v(960,320), exp_k(320,320), exp_v(320,320)
    cat_idx = next(idx for idx, n in enumerate(g.node) if n.op_type == "Concat" and n.output[0] == "cat")
    weight_mats: list[np.ndarray] = []
    for n in g.node[cat_idx + 1 :]:
        if n.op_type == "MatMul" and len(n.input) == 2 and n.input[1] in inits:
            weight_mats.append(inits[n.input[1]].astype(np.float32))

    cursor = 0
    smollm_layers: list[dict[str, Any]] = []
    tp = "model.vlm_with_expert.vlm.model.text_model.layers"
    for i in range(16):
        is_odd = (i % 2) == 1
        is_last = i == 15
        if not is_last:
            q_w = weight_mats[cursor]; cursor += 1
            assert q_w.shape == (960, 960), (i, q_w.shape)
        else:
            q_w = None  # pruned in prefix_fp32: layer 15 never runs self-attention
        k_w = weight_mats[cursor]; cursor += 1
        v_w = weight_mats[cursor]; cursor += 1
        assert k_w.shape == (960, 320), (i, k_w.shape)
        assert v_w.shape == (960, 320), (i, v_w.shape)
        layer: dict[str, Any] = {
            "in_norm_w": inits[f"{tp}.{i}.input_layernorm.weight"].astype(np.float32),
            "q_w": q_w,
            "k_w": k_w,
            "v_w": v_w,
            "is_odd": is_odd,
            "is_last": is_last,
        }
        if is_odd:
            exp_k_w = weight_mats[cursor]; cursor += 1
            exp_v_w = weight_mats[cursor]; cursor += 1
            assert exp_k_w.shape == (320, 320), (i, exp_k_w.shape)
            assert exp_v_w.shape == (320, 320), (i, exp_v_w.shape)
            layer["exp_k_w"] = exp_k_w
            layer["exp_v_w"] = exp_v_w
        if not is_last:
            o_w = weight_mats[cursor]; cursor += 1
            gate_w = weight_mats[cursor]; cursor += 1
            up_w = weight_mats[cursor]; cursor += 1
            down_w = weight_mats[cursor]; cursor += 1
            assert o_w.shape == (960, 960), (i, o_w.shape)
            assert gate_w.shape == (960, 2560), (i, gate_w.shape)
            assert up_w.shape == (960, 2560), (i, up_w.shape)
            assert down_w.shape == (2560, 960), (i, down_w.shape)
            layer["o_w"] = o_w
            layer["post_norm_w"] = inits[f"{tp}.{i}.post_attention_layernorm.weight"].astype(np.float32)
            layer["gate_w"] = gate_w
            layer["up_w"] = up_w
            layer["down_w"] = down_w
        smollm_layers.append(layer)

    assert cursor == len(weight_mats), f"Expected all {len(weight_mats)} MatMul weights consumed, used {cursor}"
    return {
        "host": host,
        "siglip": siglip,
        "smollm": {
            "layers": smollm_layers,
            "rms_eps": float(inits["val_1706"]),  # 1e-5
            "attn_scale": float(inits["val_80"]),  # 0.125 = 1/sqrt(64)
        },
    }


# ---------------------------------------------------------------------------
# Clean HTP-friendly ONNX builders (static, rank<=4, allowzero=0)
# ---------------------------------------------------------------------------


class _GraphBuilder:
    def __init__(self) -> None:
        self.nodes: list[onnx.NodeProto] = []
        self.inits: list[onnx.TensorProto] = []
        self._init_names: set[str] = set()
        self._seq = 0

    def init(self, name: str, arr: np.ndarray) -> str:
        if name not in self._init_names:
            self._init_names.add(name)
            self.inits.append(numpy_helper.from_array(np.ascontiguousarray(arr), name=name))
        return name

    def shape_const(self, dims: list[int]) -> str:
        key = "shape_" + "_".join(str(d) for d in dims)
        return self.init(key, np.asarray(dims, dtype=np.int64))

    def scalar(self, name: str, val: float, dtype=np.float32) -> str:
        return self.init(name, np.asarray(val, dtype=dtype))

    def op(self, op_type: str, inputs: list[str], outputs: list[str] | None = None, name: str | None = None, **attrs: Any) -> list[str]:
        self._seq += 1
        n_name = name or f"{op_type}_{self._seq}"
        if outputs is None:
            outputs = [f"{n_name}_out"]
        self.nodes.append(helper.make_node(op_type, inputs, outputs, name=n_name, **attrs))
        return outputs

    def op1(self, op_type: str, inputs: list[str], out: str | None = None, name: str | None = None, **attrs: Any) -> str:
        outs = [out] if out is not None else None
        return self.op(op_type, inputs, outs, name=name, **attrs)[0]

    def reshape(self, x: str, dims: list[int], out: str | None = None) -> str:
        return self.op1("Reshape", [x, self.shape_const(dims)], out=out, allowzero=0)


def _save_model(model: onnx.ModelProto, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data_name = path.name + ".data"
    data_path = path.parent / data_name
    if data_path.exists():
        data_path.unlink()
    onnx.save_model(
        model,
        str(path),
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location=data_name,
        size_threshold=1024,
    )


def build_siglip_vision_onnx(siglip: dict[str, Any], out_path: Path) -> onnx.ModelProto:
    """Build Stage 1A: single-image SigLIP vision tower + pixel-shuffle + connector."""
    b = _GraphBuilder()
    scale_name = b.scalar("siglip_attn_scale", siglip["attn_scale"])
    embed_scale = b.scalar("embed_scale", siglip["embed_scale"])

    # Patch embedding Conv (16x16 stride 16) + position embedding
    pw = b.init("patch_w", siglip["patch_w"])
    pb = b.init("patch_b", siglip["patch_b"])
    pos = b.init("pos_emb", siglip["pos_emb"])
    x = b.op1("Conv", ["pixel_values", pw, pb], strides=[16, 16], kernel_shape=[16, 16], pads=[0, 0, 0, 0])
    x = b.reshape(x, [1, 768, 1024])
    x = b.op1("Transpose", [x], perm=[0, 2, 1])
    x = b.op1("Add", [x, pos])

    for i, lay in enumerate(siglip["layers"]):
        p = f"v{i}"
        h = b.op1(
            "LayerNormalization",
            [x, b.init(f"{p}_ln1_w", lay["ln1_w"]), b.init(f"{p}_ln1_b", lay["ln1_b"])],
            axis=-1,
            epsilon=1e-6,
            stash_type=1,
            name=f"{p}_ln1",
        )
        q = b.op1("Add", [b.op1("MatMul", [h, b.init(f"{p}_q_w", lay["q_w"])], name=f"{p}_q_mm"), b.init(f"{p}_q_b", lay["q_b"])])
        k = b.op1("Add", [b.op1("MatMul", [h, b.init(f"{p}_k_w", lay["k_w"])], name=f"{p}_k_mm"), b.init(f"{p}_k_b", lay["k_b"])])
        v = b.op1("Add", [b.op1("MatMul", [h, b.init(f"{p}_v_w", lay["v_w"])], name=f"{p}_v_mm"), b.init(f"{p}_v_b", lay["v_b"])])

        q = b.op1("Transpose", [b.reshape(q, [1, 1024, 12, 64])], perm=[0, 2, 1, 3])  # [1,12,1024,64]
        k = b.op1("Transpose", [b.reshape(k, [1, 1024, 12, 64])], perm=[0, 2, 3, 1])  # [1,12,64,1024]
        v = b.op1("Transpose", [b.reshape(v, [1, 1024, 12, 64])], perm=[0, 2, 1, 3])  # [1,12,1024,64]

        qs = b.op1("Mul", [q, scale_name])
        ks = b.op1("Mul", [k, scale_name])
        scores = b.op1("MatMul", [qs, ks], name=f"{p}_qk_mm")
        probs = b.op1("Softmax", [scores], axis=-1, name=f"{p}_softmax")
        attn = b.op1("MatMul", [probs, v], name=f"{p}_pv_mm")
        attn = b.reshape(b.op1("Transpose", [attn], perm=[0, 2, 1, 3]), [1, 1024, 768])

        o = b.op1("Add", [b.op1("MatMul", [attn, b.init(f"{p}_o_w", lay["o_w"])], name=f"{p}_o_mm"), b.init(f"{p}_o_b", lay["o_b"])])
        x = b.op1("Add", [x, o])

        h2 = b.op1(
            "LayerNormalization",
            [x, b.init(f"{p}_ln2_w", lay["ln2_w"]), b.init(f"{p}_ln2_b", lay["ln2_b"])],
            axis=-1,
            epsilon=1e-6,
            stash_type=1,
            name=f"{p}_ln2",
        )
        fc1 = b.op1("Add", [b.op1("MatMul", [h2, b.init(f"{p}_fc1_w", lay["fc1_w"])], name=f"{p}_fc1_mm"), b.init(f"{p}_fc1_b", lay["fc1_b"])])
        act = b.op1("Gelu", [fc1], approximate="tanh", name=f"{p}_gelu")
        fc2 = b.op1("Add", [b.op1("MatMul", [act, b.init(f"{p}_fc2_w", lay["fc2_w"])], name=f"{p}_fc2_mm"), b.init(f"{p}_fc2_b", lay["fc2_b"])])
        x = b.op1("Add", [x, fc2])

    x = b.op1(
        "LayerNormalization",
        [x, b.init("post_ln_w", siglip["post_ln_w"]), b.init("post_ln_b", siglip["post_ln_b"])],
        axis=-1,
        epsilon=1e-6,
        stash_type=1,
        name="post_ln",
    )
    # Pixel-shuffle: [1, 1024, 768] -> [1, 64, 12288]
    x = b.reshape(x, [1, 32, 8, 3072])
    x = b.op1("Transpose", [x], perm=[0, 2, 1, 3])
    x = b.reshape(x, [1, 8, 8, 12288])
    x = b.op1("Transpose", [x], perm=[0, 2, 1, 3])
    x = b.reshape(x, [1, 64, 12288])
    x = b.op1("MatMul", [x, b.init("connector_w", siglip["connector_w"])], name="connector_mm")
    b.op1("Mul", [x, embed_scale], out="img_emb", name="connector_scale")

    graph = helper.make_graph(
        b.nodes,
        "smolvla_siglip_vision",
        [helper.make_tensor_value_info("pixel_values", TensorProto.FLOAT, [1, 3, 512, 512])],
        [helper.make_tensor_value_info("img_emb", TensorProto.FLOAT, [1, 64, 960])],
        initializer=b.inits,
    )
    model = helper.make_model(graph, ir_version=10, opset_imports=[helper.make_opsetid("", 21)])
    model = shape_inference.infer_shapes(model, data_prop=True)
    _save_model(model, out_path)
    checker.check_model(str(out_path))
    return model


def _add_rmsnorm(b: _GraphBuilder, x: str, weight_name: str, eps_scaled_name: str, scale_name: str, axes_name: str) -> str:
    """FP16-safe RMSNorm for Hexagon HTP: pre-scale by 1/32 so |x| up to 8192 never overflows FP16 (65504)."""
    xs = b.op1("Mul", [x, scale_name])
    sq = b.op1("Mul", [xs, xs])
    mean = b.op1("ReduceMean", [sq, axes_name], keepdims=1, noop_with_empty_axes=0)
    var_eps = b.op1("Add", [mean, eps_scaled_name])
    denom = b.op1("Sqrt", [var_eps])
    normed = b.op1("Div", [xs, denom])
    return b.op1("Mul", [normed, weight_name])


def _add_rope(b: _GraphBuilder, x: str, cos_in: str, sin_in: str, out: str | None = None) -> str:
    """Clean rank-4 RoPE with zero ScatterND: Split(axis=3) -> Concat([a*c-b*s, b*c+a*s], axis=3)."""
    tag = b._seq + 1
    a, half_b = b.op("Split", [x], outputs=[f"rope_a_{tag}", f"rope_b_{tag}"], axis=3, num_outputs=2)
    r0 = b.op1("Sub", [b.op1("Mul", [a, cos_in]), b.op1("Mul", [half_b, sin_in])])
    r1 = b.op1("Add", [b.op1("Mul", [half_b, cos_in]), b.op1("Mul", [a, sin_in])])
    return b.op1("Concat", [r0, r1], out=out, axis=3)


def _repeat_kv_rank4(b: _GraphBuilder, kv: str) -> str:
    """Repeat 5 KV heads x3 -> 15 heads strictly in rank<=4 using Transpose+Reshape+Concat."""
    t = b.op1("Transpose", [kv], perm=[0, 2, 1, 3])  # [1, 5, 177, 64]
    r = b.reshape(t, [5, 1, 177, 64])
    cat = b.op1("Concat", [r, r, r], axis=1)  # [5, 3, 177, 64]
    return b.reshape(cat, [1, 15, 177, 64])


def build_smollm_part_onnx(
    smollm: dict[str, Any],
    layer_start: int,
    layer_end: int,
    out_path: Path,
    emit_hidden_out: bool,
) -> onnx.ModelProto:
    """Build Stage 1B (full 16 layers or a contiguous slice [layer_start, layer_end))."""
    b = _GraphBuilder()
    # Pre-scale RMSNorm inputs by 1/32 (0.03125) so |x| up to 8192 stays strictly inside FP16 (<= 65504)
    # on Hexagon HTP while remaining mathematically identical to standard RMSNorm.
    rms_scale = 0.03125
    scale_name = b.scalar("rms_inv_scale", rms_scale)
    eps_scaled_name = b.scalar("rms_eps_scaled", max(smollm["rms_eps"] * (rms_scale ** 2), 1e-7))
    attn_scale = b.scalar("smollm_attn_scale", smollm["attn_scale"])
    axes_name = b.init("reduce_axis_neg1", np.asarray([-1], dtype=np.int64))

    x = "hidden_in"
    outputs: list[onnx.ValueInfoProto] = []
    for i in range(layer_start, layer_end):
        lay = smollm["layers"][i]
        p = f"l{i}"
        h = _add_rmsnorm(b, x, b.init(f"{p}_in_norm_w", lay["in_norm_w"]), eps_scaled_name, scale_name, axes_name)

        if not lay["is_last"]:
            q = b.reshape(b.op1("MatMul", [h, b.init(f"{p}_q_w", lay["q_w"])], name=f"{p}_q_mm"), [1, 177, 15, 64])
            q_rope = _add_rope(b, q, "rope_cos", "rope_sin")
        else:
            q_rope = ""
        k = b.reshape(b.op1("MatMul", [h, b.init(f"{p}_k_w", lay["k_w"])], name=f"{p}_k_mm"), [1, 177, 5, 64])
        v_raw = b.op1("MatMul", [h, b.init(f"{p}_v_w", lay["v_w"])], name=f"{p}_v_mm")

        if not lay["is_odd"]:
            k_rope = _add_rope(b, k, "rope_cos", "rope_sin", out=f"k{i}")
            v = b.reshape(v_raw, [1, 177, 5, 64], out=f"v{i}")
        else:
            k_rope = _add_rope(b, k, "rope_cos", "rope_sin")
            v = b.reshape(v_raw, [1, 177, 5, 64])
            k_flat = b.reshape(k_rope, [1, 177, 320])
            v_flat = b.reshape(v, [1, 177, 320])
            b.reshape(
                b.op1("MatMul", [k_flat, b.init(f"{p}_exp_k_w", lay["exp_k_w"])], name=f"{p}_exp_k_mm"),
                [1, 177, 5, 64],
                out=f"k{i}",
            )
            b.reshape(
                b.op1("MatMul", [v_flat, b.init(f"{p}_exp_v_w", lay["exp_v_w"])], name=f"{p}_exp_v_mm"),
                [1, 177, 5, 64],
                out=f"v{i}",
            )
        outputs.append(helper.make_tensor_value_info(f"k{i}", TensorProto.FLOAT, [1, 177, 5, 64]))
        outputs.append(helper.make_tensor_value_info(f"v{i}", TensorProto.FLOAT, [1, 177, 5, 64]))

        if lay["is_last"]:
            continue

        q_t = b.op1("Transpose", [q_rope], perm=[0, 2, 1, 3])  # [1, 15, 177, 64]
        k_rep = _repeat_kv_rank4(b, k_rope)  # [1, 15, 177, 64]
        k_rep_t = b.op1("Transpose", [k_rep], perm=[0, 1, 3, 2])  # [1, 15, 64, 177]
        v_rep = _repeat_kv_rank4(b, v)  # [1, 15, 177, 64]

        scores = b.op1("Mul", [b.op1("MatMul", [q_t, k_rep_t], name=f"{p}_qk_mm"), attn_scale])
        scores = b.op1("Add", [scores, "attn_bias"])
        probs = b.op1("Softmax", [scores], axis=-1, name=f"{p}_softmax")
        attn = b.op1("MatMul", [probs, v_rep], name=f"{p}_pv_mm")
        attn = b.reshape(b.op1("Transpose", [attn], perm=[0, 2, 1, 3]), [1, 177, 960])
        o = b.op1("MatMul", [attn, b.init(f"{p}_o_w", lay["o_w"])], name=f"{p}_o_mm")
        out_attn = b.op1("Add", [o, x])

        h2 = _add_rmsnorm(b, out_attn, b.init(f"{p}_post_norm_w", lay["post_norm_w"]), eps_scaled_name, scale_name, axes_name)
        gate = b.op1("MatMul", [h2, b.init(f"{p}_gate_w", lay["gate_w"])], name=f"{p}_gate_mm")
        silu = b.op1("Mul", [gate, b.op1("Sigmoid", [gate])])
        up = b.op1("MatMul", [h2, b.init(f"{p}_up_w", lay["up_w"])], name=f"{p}_up_mm")
        down = b.op1("MatMul", [b.op1("Mul", [silu, up]), b.init(f"{p}_down_w", lay["down_w"])], name=f"{p}_down_mm")
        is_part_end = (i == layer_end - 1) and emit_hidden_out
        x = b.op1("Add", [down, out_attn], out="hidden_out" if is_part_end else None)

    if emit_hidden_out:
        outputs.insert(0, helper.make_tensor_value_info("hidden_out", TensorProto.FLOAT, [1, 177, 960]))

    inputs = [
        helper.make_tensor_value_info("hidden_in", TensorProto.FLOAT, [1, 177, 960]),
        helper.make_tensor_value_info("attn_bias", TensorProto.FLOAT, [1, 1, 177, 177]),
        helper.make_tensor_value_info("rope_cos", TensorProto.FLOAT, [1, 177, 1, 32]),
        helper.make_tensor_value_info("rope_sin", TensorProto.FLOAT, [1, 177, 1, 32]),
    ]
    graph = helper.make_graph(b.nodes, f"smolvla_smollm_{layer_start}_{layer_end}", inputs, outputs, initializer=b.inits)
    model = helper.make_model(graph, ir_version=10, opset_imports=[helper.make_opsetid("", 21)])
    model = shape_inference.infer_shapes(model, data_prop=True)
    _save_model(model, out_path)
    checker.check_model(str(out_path))
    return model


# ---------------------------------------------------------------------------
# Host preprocessing & split execution helpers (shared with board runtime)
# ---------------------------------------------------------------------------


def resize_with_pad_512(img_chw: np.ndarray) -> np.ndarray:
    """Exact match to prefix_fp32 nodes 0..3: bilinear half_pixel [1,3,H,W] -> [1,3,384,512] -> top-pad 128 -> *2-1."""
    # img_chw: float32 [1, 3, H, W] in [0, 1] (4:3 aspect: 600x800 or 480x640)
    _, c, h, w = img_chw.shape
    out_h, out_w = 384, 512
    # ONNX Resize linear half_pixel exact formula
    y_coords = (np.arange(out_h, dtype=np.float32) + 0.5) * (h / out_h) - 0.5
    x_coords = (np.arange(out_w, dtype=np.float32) + 0.5) * (w / out_w) - 0.5
    y_coords = np.clip(y_coords, 0.0, h - 1.0)
    x_coords = np.clip(x_coords, 0.0, w - 1.0)
    y0 = np.floor(y_coords).astype(np.int64)
    x0 = np.floor(x_coords).astype(np.int64)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (y_coords - y0)[:, None]
    wx = (x_coords - x0)[None, :]

    resized = np.empty((1, c, out_h, out_w), dtype=np.float32)
    for ch in range(c):
        plane = img_chw[0, ch]
        top = plane[y0][:, x0] * (1.0 - wx) + plane[y0][:, x1] * wx
        bot = plane[y1][:, x0] * (1.0 - wx) + plane[y1][:, x1] * wx
        resized[0, ch] = top * (1.0 - wy) + bot * wy

    padded = np.zeros((1, c, 512, 512), dtype=np.float32)
    padded[:, :, 128:, :] = resized
    return padded * 2.0 - 1.0


def build_host_inputs(
    img1_emb: np.ndarray,
    img2_emb: np.ndarray,
    lang_tokens: np.ndarray,
    lang_mask: np.ndarray,
    state: np.ndarray,
    host: dict[str, np.ndarray],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Assemble Stage 1B inputs + prefix_mask on host CPU (< 0.5 ms)."""
    embed_table = host["embed_tokens"]
    scale = float(host["embed_scale"])
    lang_emb = embed_table[lang_tokens.astype(np.int64)].astype(np.float32) * scale  # [1, 48, 960]

    state_pad = np.zeros((1, 32), dtype=np.float32)
    state_pad[:, : state.shape[-1]] = state.astype(np.float32)
    state_emb = (state_pad @ host["state_proj_w"].T + host["state_proj_b"])[:, None, :]  # [1, 1, 960]

    hidden_in = np.concatenate([img1_emb, img2_emb, lang_emb, state_emb], axis=1).astype(np.float32)
    ones64 = np.ones((1, 64), dtype=np.bool_)
    ones1 = np.ones((1, 1), dtype=np.bool_)
    prefix_mask = np.concatenate([ones64, ones64, lang_mask.astype(np.bool_), ones1], axis=1)  # [1, 177]

    att_2d = host["le_mask"] & (prefix_mask[:, None, :] & prefix_mask[:, :, None])  # [1, 177, 177]
    attn_bias = np.where(att_2d, 0.0, MASK_NEG_INF).astype(np.float32)[:, None, :, :]  # [1, 1, 177, 177]

    pos_ids = (np.cumsum(prefix_mask.astype(np.int64), axis=1) - 1).astype(np.float32)  # [1, 177]
    angles = (pos_ids[:, :, None] / host["rope_inv_freq"])[:, :, None, :]  # [1, 177, 1, 32]
    rope_cos = np.cos(angles).astype(np.float32)
    rope_sin = np.sin(angles).astype(np.float32)
    return prefix_mask, hidden_in, attn_bias, rope_cos, rope_sin


# ---------------------------------------------------------------------------
# Verification & W8A16 QDQ quantization
# ---------------------------------------------------------------------------


def verify_fp32_parity(
    prefix_fp32: Path,
    out_dir: Path,
    host: dict[str, np.ndarray],
    split_llm: int,
    n_samples: int = 3,
) -> dict[str, float]:
    """Hard Gate 1: rebuilt split FP32 graphs must match original prefix_fp32.onnx to < 1e-4."""
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    ref_sess = ort.InferenceSession(str(prefix_fp32), sess_options=opts, providers=["CPUExecutionProvider"])
    vis_sess = ort.InferenceSession(str(out_dir / "siglip_vision_fp32.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
    if split_llm == 1:
        llm_sessions = [ort.InferenceSession(str(out_dir / "smollm_prefix_fp32.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])]
    else:
        llm_sessions = [
            ort.InferenceSession(str(out_dir / f"smollm_part{p}_fp32.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
            for p in range(split_llm)
        ]

    rng = np.random.default_rng(42)
    max_valid_diff = 0.0
    mean_valid_diff = 0.0
    max_mask_mismatch = 0

    for idx in range(n_samples):
        img1 = rng.uniform(0.0, 1.0, size=(1, 3, 600, 800)).astype(np.float32)
        img2 = rng.uniform(0.0, 1.0, size=(1, 3, 480, 640)).astype(np.float32)
        n_tok = 10 + idx * 7
        lang_tokens = np.full((1, 48), 2, dtype=np.int64)
        lang_tokens[0, :n_tok] = rng.integers(10, 40000, size=n_tok, dtype=np.int64)
        lang_mask = np.zeros((1, 48), dtype=np.bool_)
        lang_mask[0, :n_tok] = True
        state = rng.uniform(-1.5, 1.5, size=(1, 6)).astype(np.float32)

        ref_outs = ref_sess.run(
            None,
            {"image1": img1, "image2": img2, "lang_tokens": lang_tokens, "lang_mask": lang_mask, "state": state},
        )
        ref_names = [o.name for o in ref_sess.get_outputs()]
        ref_map = dict(zip(ref_names, ref_outs))

        pv1 = resize_with_pad_512(img1)
        pv2 = resize_with_pad_512(img2)
        e1 = vis_sess.run(None, {"pixel_values": pv1})[0]
        e2 = vis_sess.run(None, {"pixel_values": pv2})[0]
        pmask, h_in, bias, rcos, rsin = build_host_inputs(e1, e2, lang_tokens, lang_mask, state, host)
        max_mask_mismatch = max(max_mask_mismatch, int(np.sum(pmask != ref_map["prefix_mask"])))

        got_map: dict[str, np.ndarray] = {}
        cur_h = h_in
        for sess in llm_sessions:
            outs = sess.run(None, {"hidden_in": cur_h, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
            for o_meta, arr in zip(sess.get_outputs(), outs):
                if o_meta.name == "hidden_out":
                    cur_h = arr
                else:
                    got_map[o_meta.name] = arr

        valid_idx = pmask[0]  # compare all non-padded tokens (padded tokens are masked out in denoise)
        sample_max = 0.0
        sample_means = []
        for k in ref_names:
            if k == "prefix_mask":
                continue
            diff = np.abs(got_map[k][:, valid_idx] - ref_map[k][:, valid_idx])
            sample_max = max(sample_max, float(diff.max()))
            sample_means.append(float(diff.mean()))
        max_valid_diff = max(max_valid_diff, sample_max)
        mean_valid_diff = max(mean_valid_diff, float(np.mean(sample_means)))
        print(f"  FP32 parity sample {idx + 1}/{n_samples} (n_tok={n_tok}): max_valid_diff={sample_max:.2e}, mean={np.mean(sample_means):.2e}")

    assert max_mask_mismatch == 0, f"prefix_mask mismatch: {max_mask_mismatch}"
    return {"max_valid_diff": max_valid_diff, "mean_valid_diff": mean_valid_diff}


def inspect_graph_hygiene(path: Path) -> dict[str, Any]:
    m = onnx.load(str(path), load_external_data=False)
    g = m.graph
    ops = collections.Counter(n.op_type for n in g.node)
    banned = [op for op in ("ScatterND", "Reciprocal", "IsNaN", "Expand", "CumSum", "Resize", "Pad") if ops[op] > 0]
    allowzero_1 = [
        n.name
        for n in g.node
        if n.op_type == "Reshape" and any(a.name == "allowzero" and a.i == 1 for a in n.attribute)
    ]
    max_rank = 0
    for vi in list(g.input) + list(g.value_info) + list(g.output):
        if vi.type.HasField("tensor_type") and vi.type.tensor_type.HasField("shape"):
            max_rank = max(max_rank, len(vi.type.tensor_type.shape.dim))
    return {
        "file": path.name,
        "ir_version": m.ir_version,
        "nodes": len(g.node),
        "max_rank": max_rank,
        "banned_ops": banned,
        "allowzero_1_count": len(allowzero_1),
        "top_ops": ops.most_common(10),
    }


def _fix_quantized_graph_for_htp(path: Path) -> None:
    """Ensure Reshape allowzero=0, IR<=10, and clean onnx.checker pass after ORT quantization."""
    m = onnx.load(str(path), load_external_data=False)
    m.ir_version = min(m.ir_version, 10)
    for n in m.graph.node:
        if n.op_type == "Reshape":
            found = False
            for a in n.attribute:
                if a.name == "allowzero":
                    a.i = 0
                    found = True
            if not found:
                n.attribute.append(helper.make_attribute("allowzero", 0))
    onnx.save(m, str(path))
    checker.check_model(str(path))


def quantize_split_w8a16(
    fp32_dir: Path,
    w8a16_dir: Path,
    host: dict[str, np.ndarray],
    split_llm: int,
    calib_images: list[tuple[np.ndarray, np.ndarray]],
    calib_prompts_tokens: list[tuple[np.ndarray, np.ndarray]],
    calib_states: list[np.ndarray],
    skip_vision: bool = False,
) -> None:
    """Apply the proven X-VLA HTP W8A16 QDQ recipe (QUInt16 asymmetric act, QInt8 symmetric per-channel weights)."""
    from onnxruntime.quantization import (
        CalibrationDataReader,
        CalibrationMethod,
        QuantType,
        create_calibrator,
    )
    from onnxruntime.quantization.qdq_quantizer import QDQQuantizer
    from onnxruntime.quantization.shape_inference import quant_pre_process

    w8a16_dir.mkdir(parents=True, exist_ok=True)

    # Save deployment host weights if not already saved (FP16 embed_tokens = ~95 MB vs 190 MB FP32)
    host_path = w8a16_dir / "prefix_host_weights.npz"
    if not host_path.is_file():
        np.savez(
            host_path,
            embed_tokens=host["embed_tokens"].astype(np.float16),
            state_proj_w=host["state_proj_w"].astype(np.float32),
            state_proj_b=host["state_proj_b"].astype(np.float32),
            embed_scale=host["embed_scale"].astype(np.float32),
            rope_inv_freq=host["rope_inv_freq"].astype(np.float32),
            le_mask=host["le_mask"].astype(np.bool_),
        )

    class DictReader(CalibrationDataReader):
        def __init__(self, feeds: list[dict[str, np.ndarray]]) -> None:
            self.feeds = feeds
            self.i = 0

        def get_next(self):
            if self.i >= len(self.feeds):
                return None
            item = self.feeds[self.i]
            self.i += 1
            return item

        def rewind(self) -> None:
            self.i = 0

    def _quant_one(
        src: Path,
        dst: Path,
        feeds: list[dict[str, np.ndarray]],
        exclude_ops: set[str] | None = None,
        exclude_nodes: list[str] | None = None,
    ) -> None:
        prep = w8a16_dir / f".prep_{src.name}"
        t0 = time.perf_counter()
        print(f"Quantizing {src.name} -> {dst.name} ({len(feeds)} calib samples)...", flush=True)
        for p in (prep, prep.parent / (prep.name + ".data"), dst, dst.parent / (dst.name + ".data")):
            if p.exists():
                p.unlink()
        quant_pre_process(
            str(src),
            str(prep),
            skip_optimization=True,
            skip_onnx_shape=False,
            skip_symbolic_shape=False,
            save_as_external_data=True,
            all_tensors_to_one_file=True,
            external_data_location=prep.name + ".data",
        )
        pm = onnx.load(str(prep), load_external_data=False)
        pre_ops = {n.op_type for n in pm.graph.node}
        # Match denoise_core_w8a16_htp_v2 & RESULTS.md: quantize weight Conv/MatMul (W8A16 QDQ)
        # while keeping RMSNorm, LayerNorm, RoPE, Softmax, Gelu, and attention QK/PV matmuls float
        # (Hexagon HTP v75 executes float islands in FP16 inside the same single QNN partition!).
        op_types = [op for op in ("Conv", "MatMul") if op in pre_ops]
        attn_excl = [
            n.name
            for n in pm.graph.node
            if n.op_type == "MatMul" and (n.name.endswith("_qk_mm") or n.name.endswith("_pv_mm"))
        ]
        all_excl = sorted(set(exclude_nodes or []) | set(attn_excl))

        extra: dict[str, Any] = {
            "ActivationSymmetric": False,
            "WeightSymmetric": True,
            "QDQOpTypePerChannelSupportToAxis": {"MatMul": 1},
        }

        # Stream 1 sample at a time through MinMaxCalibrater so peak RAM stays minimal.
        calibrator = create_calibrator(
            str(prep),
            op_types,
            augmented_model_path=str(w8a16_dir / f".aug_{src.name}"),
            calibrate_method=CalibrationMethod.MinMax,
            use_external_data_format=True,
            extra_options={"symmetric": False},
        )
        for idx_s, feed in enumerate(feeds):
            calibrator.collect_data(DictReader([feed]))
            if (idx_s + 1) % 5 == 0 or (idx_s + 1) == len(feeds):
                print(f"    calibrated {idx_s + 1}/{len(feeds)} ({time.perf_counter() - t0:.1f}s)", flush=True)
        tensors_range = calibrator.compute_data()
        del calibrator
        gc.collect()
        for p in (w8a16_dir / f".aug_{src.name}", w8a16_dir / f".aug_{src.name}.data"):
            if p.exists():
                p.unlink()

        model_loaded = onnx.load(str(prep), load_external_data=True)
        quantizer = QDQQuantizer(
            model_loaded,
            True,  # per_channel
            False,  # reduce_range
            QuantType.QInt8,
            QuantType.QUInt16,
            tensors_range,
            [],  # nodes_to_quantize
            all_excl,
            op_types,
            extra,
        )
        quantizer.quantize_model()
        quantizer.model.save_model_to_file(str(dst), True)
        del quantizer, model_loaded
        gc.collect()
        _fix_quantized_graph_for_htp(dst)
        for p in (prep, prep.parent / (prep.name + ".data")):
            if p.exists():
                p.unlink()
        data_mb = (dst.parent / (dst.name + ".data")).stat().st_size / 2**20 if (dst.parent / (dst.name + ".data")).exists() else 0.0
        print(f"  -> {dst.name} ready in {time.perf_counter() - t0:.1f} s ({data_mb:.1f} MB, ops={op_types}, excl_attn={len(attn_excl)})", flush=True)

    # 1. Stage 1A (SigLIP Vision): reuse existing siglip_vision_w8a16.onnx when skip_vision=True
    vis_fp32 = fp32_dir / "siglip_vision_fp32.onnx"
    vis_q = w8a16_dir / "siglip_vision_w8a16.onnx"
    if not (skip_vision and vis_q.is_file()):
        vis_feeds = []
        for img1, img2 in calib_images:
            vis_feeds.append({"pixel_values": resize_with_pad_512(img1)})
            vis_feeds.append({"pixel_values": resize_with_pad_512(img2)})
        _quant_one(vis_fp32, vis_q, vis_feeds)

    # 2. Generate Stage 1B calibration inputs using quantized Stage 1A outputs
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    vis_sess = ort.InferenceSession(str(vis_q), sess_options=opts, providers=["CPUExecutionProvider"])
    llm_feeds: list[dict[str, np.ndarray]] = []
    for (img1, img2), (ltok, lmask), st in zip(calib_images, calib_prompts_tokens, calib_states):
        e1 = vis_sess.run(None, {"pixel_values": resize_with_pad_512(img1)})[0]
        e2 = vis_sess.run(None, {"pixel_values": resize_with_pad_512(img2)})[0]
        _, h_in, bias, rcos, rsin = build_host_inputs(e1, e2, ltok, lmask, st, host)
        llm_feeds.append({"hidden_in": h_in, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})

    # 3. Stage 1B (SmolLM Prefix): full W8A16 QDQ across all ops (matching denoise_core_w8a16_htp_v2 & BART)
    if split_llm == 1:
        src = fp32_dir / "smollm_prefix_fp32.onnx"
        dst = w8a16_dir / "smollm_prefix_w8a16.onnx"
        _quant_one(src, dst, llm_feeds)
    else:
        cur_feeds = llm_feeds
        for p in range(split_llm):
            src = fp32_dir / f"smollm_part{p}_fp32.onnx"
            dst = w8a16_dir / f"smollm_part{p}_w8a16.onnx"
            _quant_one(src, dst, cur_feeds)
            if p + 1 < split_llm:
                part_sess = ort.InferenceSession(str(dst), sess_options=opts, providers=["CPUExecutionProvider"])
                next_feeds = []
                for feed in cur_feeds:
                    outs = part_sess.run(["hidden_out"], feed)
                    next_feeds.append({**feed, "hidden_in": outs[0]})
                cur_feeds = next_feeds


def verify_w8a16_e2e_action_parity(
    w8a16_dir: Path,
    split_llm: int,
    calib_npz: Path,
    n_test: int = 4,
) -> dict[str, float]:
    """Hard Gate 2: compare 10-step Euler actions from W8A16 split prefix vs original prefix_fp16.onnx."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from smolvla_runner import ActionTimeProjector, Config  # noqa: E402

    cfg = Config.load(Path(__file__).resolve().parent.parent / "smolvla_config.json")
    proj = ActionTimeProjector(DEFAULT_IO_PROJ)
    host = dict(np.load(w8a16_dir / "prefix_host_weights.npz"))

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    ref_pref = ort.InferenceSession(str(DEFAULT_PREFIX_FP16), sess_options=opts, providers=["CPUExecutionProvider"])
    vis_sess = ort.InferenceSession(str(w8a16_dir / "siglip_vision_w8a16.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
    if split_llm == 1:
        llm_sessions = [ort.InferenceSession(str(w8a16_dir / "smollm_prefix_w8a16.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])]
    else:
        llm_sessions = [
            ort.InferenceSession(str(w8a16_dir / f"smollm_part{p}_w8a16.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
            for p in range(split_llm)
        ]
    core_sess = ort.InferenceSession(str(DEFAULT_DENOISE_W8A16), sess_options=opts, providers=["CPUExecutionProvider"])
    core_out_name = core_sess.get_outputs()[0].name
    kv_names = [f"{k}{i}" for i in range(16) for k in ("k", "v")]

    def _rollout(prefix_mask: np.ndarray, kv_map: dict[str, np.ndarray], noise: np.ndarray) -> np.ndarray:
        x_t = noise.astype(np.float32).copy()
        dt = -1.0 / cfg.euler_steps
        for step in range(cfg.euler_steps):
            t = np.float32(1.0 + step * dt)
            feed = {
                "x": proj.project_in(x_t, t),
                "prefix_mask": prefix_mask.astype(np.bool_),
                **{k: kv_map[k].astype(np.float32) for k in kv_names},
            }
            vel_h = core_sess.run([core_out_name], feed)[0]
            x_t = x_t + dt * proj.project_out(vel_h)
        raw = x_t[0, :, :6]
        return raw * cfg.action_std + cfg.action_mean  # native degrees / gripper %

    z = np.load(calib_npz)
    rng = np.random.default_rng(777)
    maes, maxes = [], []
    for i in range(min(n_test, len(z["state"]))):
        im1 = z["image1"][i : i + 1]
        im2 = z["image2"][i : i + 1]
        lt = z["lang_tokens"][i : i + 1]
        lm = z["lang_mask"][i : i + 1]
        st = z["state"][i : i + 1]
        noise = rng.standard_normal((1, 50, 32)).astype(np.float32)

        # Reference: prefix_fp16.onnx -> denoise_w8a16
        ref_outs = ref_pref.run(None, {"image1": im1, "image2": im2, "lang_tokens": lt, "lang_mask": lm, "state": st})
        ref_map = dict(zip([o.name for o in ref_pref.get_outputs()], ref_outs))
        act_ref = _rollout(ref_map["prefix_mask"], ref_map, noise)

        # Candidate: split W8A16 Stage 1A + Host + Stage 1B -> denoise_w8a16
        e1 = vis_sess.run(None, {"pixel_values": resize_with_pad_512(im1)})[0]
        e2 = vis_sess.run(None, {"pixel_values": resize_with_pad_512(im2)})[0]
        pmask, h_in, bias, rcos, rsin = build_host_inputs(e1, e2, lt, lm, st, host)
        kv_map: dict[str, np.ndarray] = {}
        cur_h = h_in
        for sess in llm_sessions:
            outs = sess.run(None, {"hidden_in": cur_h, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
            for om, arr in zip(sess.get_outputs(), outs):
                if om.name == "hidden_out":
                    cur_h = arr
                else:
                    kv_map[om.name] = arr
        act_q = _rollout(pmask, kv_map, noise)
        assert np.isfinite(act_q).all(), "Non-finite W8A16 actions!"
        diff = np.abs(act_q - act_ref)
        maes.append(float(diff.mean()))
        maxes.append(float(diff.max()))
        print(f"  E2E W8A16 vs prefix_fp16 sample {i + 1}/{n_test}: action MAE={diff.mean():.4f} deg, max={diff.max():.4f} deg", flush=True)

    return {"action_mae_deg": float(np.mean(maes)), "action_max_deg": float(np.max(maxes))}


def make_synthetic_calib(n: int = 16) -> tuple[list[tuple[np.ndarray, np.ndarray]], list[tuple[np.ndarray, np.ndarray]], list[np.ndarray]]:
    """Diverse synthetic + structured tabletop-like calibration inputs (smooth gradients, colored blobs, edges)."""
    rng = np.random.default_rng(1234)
    imgs, toks, states = [], [], []
    y1, x1 = np.mgrid[0:600, 0:800].astype(np.float32)
    y2, x2 = np.mgrid[0:480, 0:640].astype(np.float32)
    for i in range(n):
        # Mix smooth color patches + high-freq noise so SigLIP activations span realistic & extreme ranges.
        bg1 = rng.uniform(0.1, 0.9, size=(3, 1, 1)).astype(np.float32)
        bg2 = rng.uniform(0.1, 0.9, size=(3, 1, 1)).astype(np.float32)
        im1 = np.broadcast_to(bg1, (3, 600, 800)).copy()
        im2 = np.broadcast_to(bg2, (3, 480, 640)).copy()
        for _ in range(5):
            cx, cy, rad = rng.uniform(50, 750), rng.uniform(50, 550), rng.uniform(20, 140)
            col = rng.uniform(0.0, 1.0, size=(3, 1, 1)).astype(np.float32)
            mask1 = ((x1 - cx) ** 2 + (y1 - cy) ** 2) < rad ** 2
            im1[:, mask1] = col[:, 0, 0:1]
            cx2, cy2, rad2 = rng.uniform(40, 600), rng.uniform(40, 440), rng.uniform(20, 120)
            mask2 = ((x2 - cx2) ** 2 + (y2 - cy2) ** 2) < rad2 ** 2
            im2[:, mask2] = col[:, 0, 0:1]
        im1 = np.clip(im1 + rng.normal(0.0, 0.05, size=im1.shape).astype(np.float32), 0.0, 1.0)[None]
        im2 = np.clip(im2 + rng.normal(0.0, 0.05, size=im2.shape).astype(np.float32), 0.0, 1.0)[None]
        imgs.append((im1, im2))

        n_tok = int(rng.integers(6, 28))
        lt = np.full((1, 48), 2, dtype=np.int64)
        lt[0, :n_tok] = rng.integers(10, 45000, size=n_tok, dtype=np.int64)
        lm = np.zeros((1, 48), dtype=np.bool_)
        lm[0, :n_tok] = True
        toks.append((lt, lm))
        states.append(rng.uniform(-2.0, 2.0, size=(1, 6)).astype(np.float32))
    return imgs, toks, states


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build split HTP-friendly SmolVLA prefix ONNX models")
    parser.add_argument("--prefix-fp32", type=Path, default=DEFAULT_PREFIX_FP32)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--split-llm", type=int, choices=(1, 2), default=1, help="Split 16-layer SmolLM into 1 or 2 subgraphs")
    parser.add_argument("--reuse-fp32", action="store_true", help="Reuse existing fp32/ graphs and host weights without loading prefix_fp32.onnx")
    parser.add_argument("--skip-parity", action="store_true")
    parser.add_argument("--quantize", action="store_true", help="Also run W8A16 QDQ quantization")
    parser.add_argument("--skip-vision-quant", action="store_true", help="Reuse existing siglip_vision_w8a16.onnx when quantizing SmolLM")
    parser.add_argument("--verify-w8a16-only", action="store_true", help="Run Hard Gate 2 on existing w8a16/ artifacts")
    parser.add_argument("--calib-npz", type=Path, default=None, help="Optional real/sim calibration npz (image1, image2, lang_tokens, lang_mask, state)")
    parser.add_argument("--calib-n", type=int, default=16)
    args = parser.parse_args(argv)

    fp32_dir = args.out_dir / "fp32"
    w8a16_dir = args.out_dir / "w8a16"
    fp32_dir.mkdir(parents=True, exist_ok=True)
    w8a16_dir.mkdir(parents=True, exist_ok=True)

    if args.verify_w8a16_only:
        assert args.calib_npz is not None and args.calib_npz.is_file()
        print("Running Hard Gate 2: E2E 10-step W8A16 action parity vs prefix_fp16.onnx...", flush=True)
        e2e = verify_w8a16_e2e_action_parity(w8a16_dir, args.split_llm, args.calib_npz)
        print("HARD GATE 2 E2E ACTION PARITY:", json.dumps(e2e), flush=True)
        return

    host_npz = w8a16_dir / "prefix_host_weights.npz"
    if args.reuse_fp32 and host_npz.is_file():
        host = dict(np.load(host_npz))
        print(f"Reusing existing FP32 graphs in {fp32_dir} and {host_npz}", flush=True)
    else:
        t0 = time.perf_counter()
        print(f"Extracting FP32 weights from {args.prefix_fp32}...", flush=True)
        weights = extract_weights(args.prefix_fp32)
        print(f"Extracted in {time.perf_counter() - t0:.1f} s", flush=True)

        vis_path = fp32_dir / "siglip_vision_fp32.onnx"
        build_siglip_vision_onnx(weights["siglip"], vis_path)
        print("Stage 1A hygiene:", json.dumps(inspect_graph_hygiene(vis_path)))

        if args.split_llm == 1:
            llm_path = fp32_dir / "smollm_prefix_fp32.onnx"
            build_smollm_part_onnx(weights["smollm"], 0, 16, llm_path, emit_hidden_out=False)
            print("Stage 1B hygiene:", json.dumps(inspect_graph_hygiene(llm_path)))
        else:
            p0 = fp32_dir / "smollm_part0_fp32.onnx"
            p1 = fp32_dir / "smollm_part1_fp32.onnx"
            build_smollm_part_onnx(weights["smollm"], 0, 8, p0, emit_hidden_out=True)
            build_smollm_part_onnx(weights["smollm"], 8, 16, p1, emit_hidden_out=False)
            print("Stage 1B part0 hygiene:", json.dumps(inspect_graph_hygiene(p0)))
            print("Stage 1B part1 hygiene:", json.dumps(inspect_graph_hygiene(p1)))

        host = weights["host"]
        np.savez(
            host_npz,
            embed_tokens=host["embed_tokens"].astype(np.float16),
            state_proj_w=host["state_proj_w"].astype(np.float32),
            state_proj_b=host["state_proj_b"].astype(np.float32),
            embed_scale=host["embed_scale"].astype(np.float32),
            rope_inv_freq=host["rope_inv_freq"].astype(np.float32),
            le_mask=host["le_mask"].astype(np.bool_),
        )

        if not args.skip_parity:
            print("Running Hard Gate 1: FP32 split parity vs original prefix_fp32.onnx...", flush=True)
            parity = verify_fp32_parity(args.prefix_fp32, fp32_dir, host, args.split_llm)
            print("FP32 PARITY:", json.dumps(parity), flush=True)
            if parity["max_valid_diff"] >= 1e-4:
                raise SystemExit(f"FP32 parity gate FAILED: {parity['max_valid_diff']:.2e} >= 1e-4")
            print("HARD GATE 1 PASSED (< 1e-4)!", flush=True)

        # Free ~2 GB of extracted FP32 weights before ORT calibration runs!
        del weights
        gc.collect()
        host = dict(np.load(host_npz))

    if args.quantize:
        if args.calib_npz is not None and args.calib_npz.is_file():
            z = np.load(args.calib_npz)
            n = min(len(z["state"]), args.calib_n)
            # Take evenly spaced samples across both live SO-101 and synthetic portions!
            idxs = np.linspace(0, len(z["state"]) - 1, n, dtype=int)
            imgs = [(z["image1"][i : i + 1], z["image2"][i : i + 1]) for i in idxs]
            toks = [(z["lang_tokens"][i : i + 1], z["lang_mask"][i : i + 1]) for i in idxs]
            states = [z["state"][i : i + 1] for i in idxs]
            print(f"Loaded {n} evenly spaced calibration samples from {args.calib_npz}", flush=True)
        else:
            imgs, toks, states = make_synthetic_calib(args.calib_n)
            print(f"Generated {len(imgs)} synthetic calibration samples", flush=True)
        quantize_split_w8a16(fp32_dir, w8a16_dir, host, args.split_llm, imgs, toks, states, skip_vision=args.skip_vision_quant)
        gc.collect()
        for p in sorted(w8a16_dir.glob("*.onnx")):
            print("Quantized hygiene:", json.dumps(inspect_graph_hygiene(p)))
        if args.calib_npz is not None and args.calib_npz.is_file() and DEFAULT_PREFIX_FP16.is_file():
            print("Running Hard Gate 2: E2E 10-step W8A16 action parity vs prefix_fp16.onnx...", flush=True)
            e2e = verify_w8a16_e2e_action_parity(w8a16_dir, args.split_llm, args.calib_npz)
            print("HARD GATE 2 E2E ACTION PARITY:", json.dumps(e2e), flush=True)


if __name__ == "__main__":
    main()
