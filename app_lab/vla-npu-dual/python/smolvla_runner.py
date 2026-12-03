#!/usr/bin/env python3
"""SmolVLA two-stage runner for the SO-101 arm (board-mode pipeline v1, steps 4a-4d).

    4a preprocess  (CPU)      RGB frames -> [0, 1] float at the model's camera size; joints rad -> normalized
                              state; task text -> 48 tokens
    4b Stage 1     (CPU EP)   prefix_fp16.onnx -> 177-token KV cache, 16 layers
    4c Stage 2     (QNN HTP)  denoise_core_*.onnx, N Euler steps, io projector on CPU
                              (CPU EP when testing on the laptop)
    4d postprocess (CPU)      x0[:, :6] * std + mean -> degrees / gripper 0-100 -> radians, finite check

Units at the cable: radians, joint order JOINT_NAMES. The same file runs on the laptop (core on CPU), so the
local-mode test in so101sim exercises exactly the code that is deployed to VENTUNO Q.

Camera order (fixed 11/11/2026): the dataset (Project-IRA meta/info.json) has desk_view 600x800 and wrist_left 480x640,
and the ONNX inputs are image1 [600, 800] and image2 [480, 640]. So image1 = desk_view (sim: overhead camera) and
image2 = wrist_left (sim: wrist camera). The comment in ai/smolvla_prefix/run_prefix.py ("Cam 1 wrist") is wrong.
The mapping lives in smolvla_config.json "image_inputs" so it can be flipped without code changes.

Two facts read from the prefix_fp16.onnx graph (10/11/2026) that differ from the scripts shipped in ai/:
  * The graph already resizes the images to 512 px, pads, and scales x * 2 - 1. Frames must therefore enter in
    [0, 1]; ai/smolvla_prefix/run_prefix.py scales to [-1, 1] first, which normalizes twice.
  * The state goes straight into state_proj with no mean/std step, so it must be normalized here
    (LeRobot SmolVLA: STATE uses MEAN_STD). The shipped scripts pass raw degrees.

Needs numpy, onnxruntime (with QNNExecutionProvider on the board), tokenizers and Pillow.

CLI:
    python smolvla_runner.py smoke  [--core-provider qnn|cpu]   black frames + mean pose, prints latency
    python smolvla_runner.py replay io_chunk000.npz [--core-provider qnn]
                                     re-runs inputs saved by so101sim/run_smolvla_onnx.py and compares
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
try:
    import onnxruntime as ort
except ImportError:  # Allow Config/helpers to be imported in test envs without onnxruntime
    ort = None  # type: ignore[assignment]
try:
    # App Lab python-apps-base image: ORT 1.32 ships QNN as a separate plugin EP (onnxruntime-qnn 2.x),
    # registered per process the same way as X-VLA's main.py does it.
    import onnxruntime_qnn as _ort_qnn
except ImportError:
    _ort_qnn = None
_QNN_PLUGIN_REGISTERED = False


def _register_qnn_plugin():
    global _QNN_PLUGIN_REGISTERED
    if _QNN_PLUGIN_REGISTERED or _ort_qnn is None or ort is None:
        return
    try:
        ort.register_execution_provider_library(_ort_qnn.get_ep_name(), _ort_qnn.get_library_path())
    except Exception as exc:  # noqa: BLE001 - a second registration in the same process is harmless
        if "already" not in str(exc).lower():
            raise
    _QNN_PLUGIN_REGISTERED = True

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "smolvla_config.json"
# Models bundled with the App Lab app (so101arm/python/ai/) win; otherwise use C:\RobotArm\ai\ on the laptop.
_AI_DIR = HERE / "ai" if (HERE / "ai" / "smolvla_prefix").is_dir() else HERE.parent.parent / "ai"
DEFAULT_PREFIX_DIR = _AI_DIR / "smolvla_prefix"
DEFAULT_CORE_DIR = _AI_DIR / "smolvla_w8a16"
QNN_BACKEND = "/usr/lib/libQnnHtp.so"
JOINT_NAMES = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")
N_TOKENS = 48
CHUNK = 50
NOISE_DIM = 32


class ActionTimeProjector:
    """CPU part of Stage 2: action/time embedding in, action projection out (weights from the export)."""

    def __init__(self, npz_path):
        data = np.load(npz_path)
        self.time_freq = data["time_freq"].astype(np.float32)
        self.action_in_w = data["action_in_proj_w"].astype(np.float32)
        self.action_in_b = data["action_in_proj_b"].astype(np.float32)
        self.mlp_in_w = data["action_time_mlp_in_w"].astype(np.float32)
        self.mlp_in_b = data["action_time_mlp_in_b"].astype(np.float32)
        self.mlp_out_w = data["action_time_mlp_out_w"].astype(np.float32)
        self.mlp_out_b = data["action_time_mlp_out_b"].astype(np.float32)
        self.action_out_w = data["action_out_proj_w"].astype(np.float32)
        self.action_out_b = data["action_out_proj_b"].astype(np.float32)

    def project_in(self, x_t, t):
        angle = self.time_freq * t
        time_emb = np.concatenate([np.sin(angle), np.cos(angle)], axis=-1)
        action_emb = x_t @ self.action_in_w.T + self.action_in_b
        cat = np.concatenate([action_emb, np.broadcast_to(time_emb, action_emb.shape)], axis=-1)
        h = cat @ self.mlp_in_w.T + self.mlp_in_b
        return ((h / (1.0 + np.exp(-h))) @ self.mlp_out_w.T + self.mlp_out_b).astype(np.float32)

    def project_out(self, h_norm):
        return (h_norm.astype(np.float32) @ self.action_out_w.T + self.action_out_b).astype(np.float32)


@dataclass
class Config:
    zero_rad: np.ndarray
    rad_per_unit: np.ndarray
    action_mean: np.ndarray
    action_std: np.ndarray
    state_mean: np.ndarray
    state_std: np.ndarray
    task_newline: bool = True
    euler_steps: int = 10
    image_inputs: tuple = ("overhead", "wrist")   # camera fed to (image1, image2)
    sources: dict = field(default_factory=dict)
    gripper_clip: tuple | None = None

    @classmethod
    def load(cls, path=DEFAULT_CONFIG):
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if tuple(raw["joint_names"]) != JOINT_NAMES:
            raise ValueError(f"{path}: joint_names must be {JOINT_NAMES}")
        vec = lambda section, key: np.asarray(raw[section][key], dtype=np.float64).reshape(6)
        rpu = vec("calibration", "rad_per_unit")
        if "gripper_clip" in raw["calibration"]:
            raw_clip = raw["calibration"]["gripper_clip"]
            g_clip = None if raw_clip is None else (float(raw_clip[0]), float(raw_clip[1]))
        else:
            # Project-IRA degree/0-100 configs use rad_per_unit[5] ≈ 0.0095; native radian configs use 1.0.
            g_clip = (0.0, 100.0) if float(rpu[5]) < 0.5 else None
        cfg = cls(vec("calibration", "zero_rad"), rpu,
                  vec("action_norm", "mean"), vec("action_norm", "std"),
                  vec("state_norm", "mean"), vec("state_norm", "std"),
                  bool(raw.get("task_newline", True)), int(raw.get("euler_steps", 10)),
                  tuple(raw.get("image_inputs", {}).get(k, d) for k, d in (("image1", "overhead"), ("image2", "wrist"))),
                  {k: raw[k].get("source", "") for k in ("calibration", "action_norm", "state_norm")},
                  gripper_clip=g_clip)
        if sorted(cfg.image_inputs) != ["overhead", "wrist"]:
            raise ValueError(f"{path}: image_inputs must map image1/image2 to 'overhead' and 'wrist' (one each)")
        if np.any(cfg.rad_per_unit == 0) or np.any(cfg.action_std <= 0) or np.any(cfg.state_std <= 0):
            raise ValueError(f"{path}: rad_per_unit and std values must be non-zero")
        if cfg.euler_steps < 1:
            raise ValueError(f"{path}: euler_steps must be positive")
        return cfg

    def rad_to_native(self, q_rad):
        """MuJoCo/servo radians -> dataset units (native radians, or legacy degrees / gripper 0-100)."""
        native = (np.asarray(q_rad, dtype=np.float64) - self.zero_rad) / self.rad_per_unit
        if self.gripper_clip is not None:
            native[..., 5] = np.clip(native[..., 5], self.gripper_clip[0], self.gripper_clip[1])
        return native

    def native_to_rad(self, native):
        return self.zero_rad + self.rad_per_unit * np.asarray(native, dtype=np.float64)


@dataclass
class Result:
    actions_rad: np.ndarray     # [50, 6] joint targets, radians, JOINT_NAMES order
    actions_native: np.ndarray  # [50, 6] degrees, gripper 0-100
    timings_ms: dict            # preprocess, prefix, core, postprocess, total
    io: dict                    # inputs and intermediates (only filled when keep_io=True)


def to_unit_rgb(frame, height, width):
    """uint8 HxWx3 array or encoded JPEG/PNG bytes -> float32 [1, 3, H, W] in [0, 1].

    Keeps the aspect ratio and pads black on the left/top (LeRobot resize_with_pad). A 640x480 sim frame
    scales exactly x1.25 to 800x600, so no padding happens for the overhead (desk_view) camera.
    """
    from PIL import Image

    if isinstance(frame, (bytes, bytearray)):
        img = Image.open(io.BytesIO(frame)).convert("RGB")
    else:
        arr = np.asarray(frame)
        if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError(f"Expected a uint8 HxWx3 RGB frame, got {arr.dtype} {arr.shape}")
        img = Image.fromarray(arr)
    w, h = img.size
    if (w, h) != (width, height):
        scale = min(width / w, height / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        canvas = Image.new("RGB", (width, height))
        canvas.paste(img.resize((nw, nh), Image.BILINEAR), (width - nw, height - nh))
        img = canvas
    out = np.asarray(img, dtype=np.float32) / 255.0
    return np.ascontiguousarray(out.transpose(2, 0, 1)[None])


def to_siglip_512(frame):
    """JPEG/PNG bytes or uint8 HxWx3 RGB -> float32 [1, 3, 512, 512] in [-1, 1] (aspect-preserving, top-padded)."""
    from PIL import Image

    if isinstance(frame, (bytes, bytearray)):
        img = Image.open(io.BytesIO(frame)).convert("RGB")
    else:
        arr = np.asarray(frame)
        if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError(f"Expected a uint8 HxWx3 RGB frame, got {arr.dtype} {arr.shape}")
        img = Image.fromarray(arr)
    w, h = img.size
    scale = min(512.0 / w, 512.0 / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    if (w, h) != (nw, nh):
        img = img.resize((nw, nh), Image.BILINEAR)
    arr = np.asarray(img, dtype=np.float32) / 255.0
    padded = np.zeros((1, 3, 512, 512), dtype=np.float32)
    padded[0, :, 512 - nh :, 512 - nw :] = arr.transpose(2, 0, 1)
    return np.ascontiguousarray(padded * 2.0 - 1.0)


def _resize_chw_to_512(img_chw):
    """Exact numpy match to prefix_fp32 nodes 0..3 for pre-decoded [1, 3, H, W] float32 in [0, 1]."""
    _, c, h, w = img_chw.shape
    scale = min(512.0 / w, 512.0 / h)
    oh, ow = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    yc = np.clip((np.arange(oh, dtype=np.float32) + 0.5) * (h / oh) - 0.5, 0.0, h - 1.0)
    xc = np.clip((np.arange(ow, dtype=np.float32) + 0.5) * (w / ow) - 0.5, 0.0, w - 1.0)
    y0, x0 = np.floor(yc).astype(np.int64), np.floor(xc).astype(np.int64)
    y1, x1 = np.minimum(y0 + 1, h - 1), np.minimum(x0 + 1, w - 1)
    wy, wx = (yc - y0)[:, None], (xc - x0)[None, :]
    res = np.empty((1, c, oh, ow), dtype=np.float32)
    for ch in range(c):
        p = img_chw[0, ch]
        res[0, ch] = (p[y0][:, x0] * (1.0 - wx) + p[y0][:, x1] * wx) * (1.0 - wy) + (
            p[y1][:, x0] * (1.0 - wx) + p[y1][:, x1] * wx
        ) * wy
    pad = np.zeros((1, c, 512, 512), dtype=np.float32)
    pad[:, :, 512 - oh :, 512 - ow :] = res
    return pad * 2.0 - 1.0


class SmolVLARunner:
    def __init__(self, prefix_dir=DEFAULT_PREFIX_DIR, core_dir=DEFAULT_CORE_DIR, *, core_provider="qnn",
                 prefix_npu_dir=None, config=None, seed=0, threads=0, qnn_backend=QNN_BACKEND):
        prefix_dir, core_dir = Path(prefix_dir), Path(core_dir)
        self.cfg = config if config is not None else Config.load()
        self.tokenizer_path = prefix_dir / "tokenizer" / "tokenizer.json"
        self.projector = ActionTimeProjector(core_dir / "io_projector_weights.npz")

        # Auto-detect split HTP NPU prefix bundle (`smolvla_prefix_npu/`) next to `smolvla_prefix/`.
        if prefix_npu_dir is None and core_provider == "qnn":
            cand = prefix_dir.parent / "smolvla_prefix_npu"
            if (cand / "prefix_host_weights.npz").is_file():
                prefix_npu_dir = cand
        elif prefix_npu_dir is not None:
            prefix_npu_dir = Path(prefix_npu_dir)
        if not self.tokenizer_path.is_file() and prefix_npu_dir is not None:
            cand_tok = prefix_npu_dir / "tokenizer.json"
            if cand_tok.is_file():
                self.tokenizer_path = cand_tok

        def options():
            so = ort.SessionOptions()
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
            if threads:
                so.intra_op_num_threads = threads
            return so

        qnn_opts = {
            "backend_path": qnn_backend,
            "htp_performance_mode": "sustained_high_performance",
            "enable_htp_fp16_precision": "1",
        }

        def make_qnn_session(model_path):
            so = options()
            so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
            if _ort_qnn is not None and hasattr(so, "add_provider_for_devices"):
                _register_qnn_plugin()
                devs = [d for d in ort.get_ep_devices() if d.ep_name == _ort_qnn.get_ep_name()]
                if not devs:
                    raise RuntimeError("QNN plugin execution provider device not discovered")
                so.add_provider_for_devices(devs, qnn_opts)
                return ort.InferenceSession(str(model_path), sess_options=so)
            if "QNNExecutionProvider" not in ort.get_available_providers():
                raise RuntimeError("QNNExecutionProvider is not available in this onnxruntime "
                                   "(use the board venv, or --core-provider cpu on the laptop)")
            return ort.InferenceSession(str(model_path), sess_options=so,
                                        providers=[("QNNExecutionProvider", qnn_opts)])

        self._npu_prefix = False
        self._vis_sess = None
        self._llm_sessions = []
        self._host_weights = None
        self.prefix = None

        if prefix_npu_dir is not None and (prefix_npu_dir / "prefix_host_weights.npz").is_file():
            vis_model = prefix_npu_dir / "siglip_vision_w8a16_ctx.onnx"
            if not vis_model.is_file():
                vis_model = prefix_npu_dir / "siglip_vision_w8a16.onnx"
            llm_models = [prefix_npu_dir / "smollm_prefix_w8a16_ctx.onnx"]
            if not llm_models[0].is_file():
                llm_models = [prefix_npu_dir / "smollm_prefix_w8a16.onnx"]
            if not llm_models[0].is_file():
                llm_models = sorted(prefix_npu_dir.glob("smollm_part*_w8a16_ctx.onnx")) or sorted(
                    prefix_npu_dir.glob("smollm_part*_w8a16.onnx")
                )
            if vis_model.is_file() and llm_models and all(p.is_file() for p in llm_models):
                self._npu_prefix = True
                self.prefix_path = vis_model
                self._host_weights = dict(np.load(prefix_npu_dir / "prefix_host_weights.npz"))
                if core_provider == "qnn":
                    self._vis_sess = make_qnn_session(vis_model)
                    self._llm_sessions = [make_qnn_session(p) for p in llm_models]
                else:
                    self._vis_sess = ort.InferenceSession(str(vis_model), sess_options=options(),
                                                          providers=["CPUExecutionProvider"])
                    self._llm_sessions = [
                        ort.InferenceSession(str(p), sess_options=options(), providers=["CPUExecutionProvider"])
                        for p in llm_models
                    ]
                self.prefix_provider = self._vis_sess.get_providers()[0]
                self.image1_hw = (600, 800)
                self.image2_hw = (480, 640)
                self.prefix_outputs = ["prefix_mask", *(f"{k}{i}" for i in range(16) for k in ("k", "v"))]

        if not self._npu_prefix:
            prefix_path = prefix_dir / "prefix_fp16.onnx"
            if not prefix_path.is_file():
                raise FileNotFoundError(prefix_path)
            self.prefix_path = prefix_path
            self.prefix = ort.InferenceSession(str(prefix_path), sess_options=options(),
                                               providers=["CPUExecutionProvider"])
            self.prefix_provider = self.prefix.get_providers()[0]
            shapes = {i.name: i.shape for i in self.prefix.get_inputs()}
            self.image1_hw = tuple(shapes["image1"][2:])
            self.image2_hw = tuple(shapes["image2"][2:])
            self.prefix_outputs = [o.name for o in self.prefix.get_outputs()]

        # Prefer cached HTP context binary for denoise core when present alongside NPU prefix.
        cached_cores = sorted(prefix_npu_dir.glob("denoise_core_*_ctx.onnx")) if (prefix_npu_dir and core_provider == "qnn") else []
        cores = cached_cores or sorted(core_dir.glob("denoise_core_*.onnx"))
        if not cores:
            raise FileNotFoundError(f"No denoise_core_*.onnx in {core_dir}")
        self.core_path = cores[0]

        if core_provider == "qnn":
            self.core = make_qnn_session(self.core_path)
        elif core_provider == "cpu":
            self.core = ort.InferenceSession(str(self.core_path), sess_options=options(),
                                             providers=["CPUExecutionProvider"])
        else:
            raise ValueError("core_provider must be 'qnn' or 'cpu'")
        self.core_provider = self.core.get_providers()[0]

        self.core_inputs = {i.name: i.type for i in self.core.get_inputs()}
        missing = set(self.core_inputs) - {"x"} - set(self.prefix_outputs)
        if missing:
            raise RuntimeError(f"Core inputs not produced by the prefix: {sorted(missing)}")
        self.rng = np.random.default_rng(seed)
        self._tokenizer = None
        self._tokens = {}

    def describe(self):
        return {"prefix": self.prefix_path.name, "prefix_provider": self.prefix_provider,
                "core": self.core_path.name, "core_provider": self.core_provider,
                "all_on_npu": self.prefix_provider == "QNNExecutionProvider" and self.core_provider == "QNNExecutionProvider",
                "image1_hw": self.image1_hw, "image2_hw": self.image2_hw,
                "image_inputs": {"image1": self.cfg.image_inputs[0], "image2": self.cfg.image_inputs[1]},
                "euler_steps": self.cfg.euler_steps, "state_norm_source": self.cfg.sources.get("state_norm", "")}

    # 4a ---------------------------------------------------------------------------------------------
    def tokenize(self, task):
        text = task.strip()
        if not text:
            raise ValueError("Task text is empty")
        if self.cfg.task_newline:
            text += "\n"
        if text not in self._tokens:
            if self._tokenizer is None:
                try:
                    from tokenizers import Tokenizer
                except ImportError as exc:
                    raise RuntimeError("pip install tokenizers") from exc
                self._tokenizer = Tokenizer.from_file(str(self.tokenizer_path))
            ids = self._tokenizer.encode(text).ids
            if len(ids) > N_TOKENS:
                print(f"WARNING: task has {len(ids)} tokens, truncated to {N_TOKENS}", file=sys.stderr)
            tokens = np.zeros((1, N_TOKENS), dtype=np.int64)
            mask = np.zeros((1, N_TOKENS), dtype=bool)
            n = min(len(ids), N_TOKENS)
            tokens[0, :n], mask[0, :n] = ids[:n], True
            self._tokens[text] = (tokens, mask)
        return self._tokens[text]

    def preprocess(self, wrist, overhead, joints_rad, task):
        joints = np.asarray(joints_rad, dtype=np.float64).reshape(6)
        if not np.isfinite(joints).all():
            raise ValueError("Non-finite joint position")
        native = self.cfg.rad_to_native(joints)
        state = ((native - self.cfg.state_mean) / self.cfg.state_std).astype(np.float32)[None]
        tokens, mask = self.tokenize(task)
        frames = {"wrist": wrist, "overhead": overhead}
        cam1, cam2 = self.cfg.image_inputs
        if self._npu_prefix:
            return {"pixel_values1": to_siglip_512(frames[cam1]), "pixel_values2": to_siglip_512(frames[cam2]),
                    "lang_tokens": tokens, "lang_mask": mask, "state": state}
        return {"image1": to_unit_rgb(frames[cam1], *self.image1_hw), "image2": to_unit_rgb(frames[cam2], *self.image2_hw),
                "lang_tokens": tokens, "lang_mask": mask, "state": state}

    # 4b ---------------------------------------------------------------------------------------------
    def run_prefix(self, feed):
        if not self._npu_prefix:
            return dict(zip(self.prefix_outputs, self.prefix.run(None, feed), strict=True))
        pv1 = feed["pixel_values1"] if "pixel_values1" in feed else _resize_chw_to_512(feed["image1"])
        pv2 = feed["pixel_values2"] if "pixel_values2" in feed else _resize_chw_to_512(feed["image2"])
        e1 = self._vis_sess.run(None, {"pixel_values": pv1})[0]
        e2 = self._vis_sess.run(None, {"pixel_values": pv2})[0]
        host = self._host_weights
        lang_emb = host["embed_tokens"][feed["lang_tokens"].astype(np.int64)].astype(np.float32) * float(host["embed_scale"])
        state_pad = np.zeros((1, 32), dtype=np.float32)
        state_pad[:, : feed["state"].shape[-1]] = feed["state"].astype(np.float32)
        state_emb = (state_pad @ host["state_proj_w"].T + host["state_proj_b"])[:, None, :]
        cur_h = np.concatenate([e1, e2, lang_emb, state_emb], axis=1).astype(np.float32)
        pmask = np.concatenate(
            [np.ones((1, 128), dtype=np.bool_), feed["lang_mask"].astype(np.bool_), np.ones((1, 1), dtype=np.bool_)],
            axis=1,
        )
        att_2d = host["le_mask"] & (pmask[:, None, :] & pmask[:, :, None])
        bias = np.where(att_2d, 0.0, -100.0).astype(np.float32)[:, None, :, :]
        pos = (np.cumsum(pmask.astype(np.int64), axis=1) - 1).astype(np.float32)
        ang = (pos[:, :, None] / host["rope_inv_freq"])[:, :, None, :]
        rcos, rsin = np.cos(ang).astype(np.float32), np.sin(ang).astype(np.float32)
        kv = {"prefix_mask": pmask}
        for sess in self._llm_sessions:
            outs = sess.run(None, {"hidden_in": cur_h, "attn_bias": bias, "rope_cos": rcos, "rope_sin": rsin})
            for om, arr in zip(sess.get_outputs(), outs):
                if om.name == "hidden_out":
                    cur_h = arr
                else:
                    kv[om.name] = arr
        return kv

    # 4c ---------------------------------------------------------------------------------------------
    def run_core(self, kv, noise):
        feed = {}
        for name, kind in self.core_inputs.items():
            if name == "x":
                continue
            value = kv[name]
            if kind != "tensor(bool)":
                value = value.astype(np.float16 if "float16" in kind else np.float32)
            feed[name] = value
        x_dtype = np.float16 if "float16" in self.core_inputs["x"] else np.float32
        x_t = np.array(noise, dtype=np.float32).reshape(1, CHUNK, NOISE_DIM)
        dt = -1.0 / self.cfg.euler_steps
        for step in range(self.cfg.euler_steps):
            t = np.float32(1.0 + step * dt)
            feed["x"] = self.projector.project_in(x_t, t).astype(x_dtype)
            x_t += dt * self.projector.project_out(self.core.run(None, feed)[0])
        return x_t

    # 4d ---------------------------------------------------------------------------------------------
    def postprocess(self, x0):
        native = x0[0, :, :6].astype(np.float64) * self.cfg.action_std + self.cfg.action_mean
        if not np.isfinite(native).all():
            raise RuntimeError("Model produced a non-finite action chunk")
        if self.cfg.gripper_clip is not None:
            native[:, 5] = np.clip(native[:, 5], self.cfg.gripper_clip[0], self.cfg.gripper_clip[1])
        return native, self.cfg.native_to_rad(native)

    def infer(self, wrist, overhead, joints_rad, task, *, noise=None, keep_io=False):
        t0 = time.perf_counter()
        feed = self.preprocess(wrist, overhead, joints_rad, task)
        t1 = time.perf_counter()
        kv = self.run_prefix(feed)
        t2a = time.perf_counter()
        if noise is None:
            noise = self.rng.standard_normal((1, CHUNK, NOISE_DIM)).astype(np.float32)
        x0 = self.run_core(kv, noise)
        t2b = time.perf_counter()
        native, rad = self.postprocess(x0)
        t3 = time.perf_counter()
        ms = lambda a, b: round((b - a) * 1000, 1)
        timings = {"preprocess": ms(t0, t1), "prefix": ms(t1, t2a), "core": ms(t2a, t2b),
                   "postprocess": ms(t2b, t3), "total": ms(t0, t3)}
        record = {}
        if keep_io:
            record = {**feed, **{f"kv_{k}": v for k, v in kv.items()}, "joints_rad": np.asarray(joints_rad),
                      "noise": np.asarray(noise, dtype=np.float32), "x0": x0,
                      "actions_native": native, "actions_rad": rad}
        return Result(rad, native, timings, record)


def save_io(path, result, meta):
    """Save one chunk's inputs/outputs so the board can replay them on the NPU (see `replay`)."""
    np.savez_compressed(path, **result.io, meta=np.array(json.dumps(meta)))


def _compare(label, ours, ref):
    err = np.abs(np.asarray(ours, dtype=np.float64) - np.asarray(ref, dtype=np.float64))
    per_joint = " ".join(f"{n}={e:.3f}" for n, e in zip(JOINT_NAMES, err.mean(axis=0)))
    print(f"{label}: MAE {err.mean():.4f}  max {err.max():.4f}  (deg / gripper units)\n    per joint MAE: {per_joint}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("smoke", "replay"))
    parser.add_argument("io_file", nargs="?", type=Path, help="replay: npz saved by so101sim/run_smolvla_onnx.py")
    parser.add_argument("--core-provider", choices=("qnn", "cpu"), default="qnn")
    parser.add_argument("--prefix-dir", type=Path, default=DEFAULT_PREFIX_DIR)
    parser.add_argument("--core-dir", type=Path, default=DEFAULT_CORE_DIR)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--qnn-backend", default=QNN_BACKEND)
    parser.add_argument("--task", default="Place the ball into the bowl to clear the desk")
    parser.add_argument("--repeat", type=int, default=3, help="smoke: number of timed inferences")
    args = parser.parse_args()

    t = time.perf_counter()
    runner = SmolVLARunner(args.prefix_dir, args.core_dir, core_provider=args.core_provider,
                           config=Config.load(args.config), qnn_backend=args.qnn_backend)
    print(f"Loaded in {(time.perf_counter() - t) * 1000:.0f} ms: {json.dumps(runner.describe())}")

    if args.command == "smoke":
        size = dict(zip(runner.cfg.image_inputs, (runner.image1_hw, runner.image2_hw)))
        wrist = np.zeros((*size["wrist"], 3), dtype=np.uint8)
        overhead = np.zeros((*size["overhead"], 3), dtype=np.uint8)
        joints = runner.cfg.native_to_rad(runner.cfg.state_mean)
        for i in range(max(1, args.repeat)):
            res = runner.infer(wrist, overhead, joints, args.task)
            print(f"[{i + 1}] {res.timings_ms}  chunk {res.actions_rad.shape} "
                  f"native min {res.actions_native.min():.1f} max {res.actions_native.max():.1f}")
        print("SMOKE OK")
        return

    if args.io_file is None:
        parser.error("replay needs the npz file")
    saved = np.load(args.io_file)
    meta = json.loads(str(saved["meta"]))
    print(f"Replaying {args.io_file.name}: saved with {meta.get('core_provider')} on {meta.get('host', '?')}")
    feed = {k: saved[k] for k in ("image1", "image2", "lang_tokens", "lang_mask", "state")}
    kv_saved = {k[3:]: saved[k] for k in saved.files if k.startswith("kv_")}

    # 1) Core only, from the saved KV cache: isolates Stage 2 (e.g. NPU w8a16 vs laptop CPU).
    native_core, _ = runner.postprocess(runner.run_core(kv_saved, saved["noise"]))
    _compare("Stage 2 only (saved KV -> core)", native_core, saved["actions_native"])
    # 2) Full pipeline from the saved model inputs: adds Stage 1 on this CPU.
    t = time.perf_counter()
    kv = runner.run_prefix(feed)
    prefix_ms = (time.perf_counter() - t) * 1000
    kv_err = max(float(np.abs(kv[k].astype(np.float32) - kv_saved[k].astype(np.float32)).max()) for k in kv_saved)
    print(f"Stage 1 here: {prefix_ms:.0f} ms, max |KV - saved KV| = {kv_err:.4g}")
    t = time.perf_counter()
    native_full, _ = runner.postprocess(runner.run_core(kv, saved["noise"]))
    core_ms = (time.perf_counter() - t) * 1000
    print(f"Stage 2 here ({runner.core_provider}): {core_ms:.0f} ms for {runner.cfg.euler_steps} steps")
    _compare("Full pipeline (saved inputs -> prefix -> core)", native_full, saved["actions_native"])


if __name__ == "__main__":
    main()
