#!/usr/bin/env python3
"""Arduino App Lab Entrypoint: Full Standalone X-VLA LIBERO W8A16 on Qualcomm Hexagon HTP v75 NPU.

Runs 100% of lerobot/xvla-libero (Stage 1A DaViT + Stage 1B BART + Stage 2 24L Core) inside
Arduino App Lab with zero PyTorch / LeRobot / Transformers / SciPy dependencies.

Services started:
  - TCP  0.0.0.0:8766 : Full on-board binary RPC server for live_view_xvla.py --variant full-onboard
  - HTTP 0.0.0.0:8080 : Live NPU dashboard & interactive 10-chunk Hexagon HTP v75 benchmark
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

APP_DIR = Path(__file__).resolve().parent.parent

import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

try:
    import onnxruntime_qnn as _ort_qnn

    ort.register_execution_provider_library(_ort_qnn.get_ep_name(), _ort_qnn.get_library_path())
except ImportError:
    _ort_qnn = None

MODELS_DIR = APP_DIR / "models"
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1)


def bilinear_resize_chw(img_chw: np.ndarray, out_h: int = 224, out_w: int = 224) -> np.ndarray:
    c, in_h, in_w = img_chw.shape
    if in_h == out_h and in_w == out_w:
        return img_chw.astype(np.float32, copy=False)

    def _w(in_n: int, out_n: int):
        coord = np.clip((np.arange(out_n, dtype=np.float64) + 0.5) * (in_n / float(out_n)) - 0.5, 0.0, in_n - 1.0)
        lo = np.floor(coord).astype(np.int64)
        hi = np.minimum(lo + 1, in_n - 1)
        return lo, hi, (coord - lo).astype(np.float32)

    ly, hy, wy = _w(in_h, out_h)
    tmp = img_chw[:, ly, :] * (1.0 - wy[None, :, None]) + img_chw[:, hy, :] * wy[None, :, None]
    lx, hx, wx = _w(in_w, out_w)
    out = tmp[:, :, lx] * (1.0 - wx[None, None, :]) + tmp[:, :, hx] * wx[None, None, :]
    return np.ascontiguousarray(out, dtype=np.float32)


def preprocess_raw_images(v0_u8: np.ndarray, v1_u8: np.ndarray, flip_view0: bool = True):
    v0_src = np.ascontiguousarray(v0_u8[::-1, ::-1]) if flip_view0 else v0_u8
    v0 = (v0_src.transpose(2, 0, 1).astype(np.float32) / 255.0 - IMAGENET_MEAN) / IMAGENET_STD
    v1 = (v1_u8.transpose(2, 0, 1).astype(np.float32) / 255.0 - IMAGENET_MEAN) / IMAGENET_STD
    return bilinear_resize_chw(v0, 224, 224)[None, ...], bilinear_resize_chw(v1, 224, 224)[None, ...]


def preprocess_raw_proprio(eef_pos: np.ndarray, eef_mat: np.ndarray) -> np.ndarray:
    p = np.zeros((1, 20), dtype=np.float32)
    p[0, 0:3] = eef_pos
    p[0, 3:6] = eef_mat[:, 0]
    p[0, 6:9] = eef_mat[:, 1]
    return p


def tokenize_bart(tok: Tokenizer, text: str, max_length: int = 50) -> np.ndarray:
    ids = list(tok.encode(str(text)).ids)[:max_length]
    if len(ids) < max_length:
        ids.extend([1] * (max_length - len(ids)))
    return np.array(ids, dtype=np.int64)


def rot6d_to_rotmat(r6: np.ndarray) -> np.ndarray:
    a1, a2 = r6[..., :3], r6[..., 3:6]
    b1 = a1 / (np.linalg.norm(a1, axis=-1, keepdims=True) + 1e-6)
    b2 = a2 - np.sum(b1 * a2, axis=-1, keepdims=True) * b1
    b2 = b2 / (np.linalg.norm(b2, axis=-1, keepdims=True) + 1e-6)
    return np.stack([b1, b2, np.cross(b1, b2)], axis=-1)


def rotmat_to_axis_angle_single(R: np.ndarray) -> np.ndarray:
    tr = float(R[0, 0] + R[1, 1] + R[2, 2])
    if tr > 0.0:
        s = np.sqrt(tr + 1.0) * 2.0
        w, x, y, z = 0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        w, x, y, z = (R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        w, x, y, z = (R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        w, x, y, z = (R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s
    if w < 0.0:
        w, x, y, z = -w, -x, -y, -z
    w = float(np.clip(w, -1.0, 1.0))
    den = np.sqrt(max(0.0, 1.0 - w * w))
    if den < 1e-8:
        return np.zeros(3, dtype=np.float32)
    return (np.array([x, y, z], dtype=np.float64) * (2.0 * np.arccos(w) / den)).astype(np.float32)


def ee6d_to_libero7(ee6d_20: np.ndarray) -> np.ndarray:
    pos = ee6d_20[..., :3]
    R = rot6d_to_rotmat(ee6d_20[..., 3:9]).reshape(-1, 3, 3)
    aa = np.stack([rotmat_to_axis_angle_single(R[i]) for i in range(len(R))], axis=0).reshape(*ee6d_20.shape[:-1], 3)
    grip = np.where(ee6d_20[..., 9:10] > 0.5, 1.0, -1.0)
    return np.concatenate([pos, aa, grip], axis=-1).astype(np.float32)


class XVLALiberoProjectorFull:
    def __init__(self, npz_path: Path):
        d = np.load(npz_path)
        self.enc_fc = d["action_encoder_fc"]
        self.enc_b = d["action_encoder_bias"]
        self.dec_fc = d["action_decoder_fc"]
        self.dec_b = d["action_decoder_bias"]
        self.soft_hub = d["soft_prompt_hub"]
        self.vlm_w_t = np.ascontiguousarray(d["vlm_proj_w"].T)
        self.vlm_b = d["vlm_proj_b"]
        self.aux_w_t = np.ascontiguousarray(d["aux_visual_proj_w"].T)
        self.aux_b = d["aux_visual_proj_b"]
        self.pos_emb = d["pos_emb"]
        self.chunk_size = int(d["chunk_size"])
        self.dim_action = int(d["dim_action"])
        self.context_len = int(d["context_len"])
        self.gripper_idx = tuple(int(i) for i in d["gripper_idx"])
        self._freqs = np.exp(-np.log(100.0) * np.arange(16, dtype=np.float64) / 16)
        # Precompute empty-view aux bias + positional embeddings for views 2 & 3 (rows 50..149)
        n = self.chunk_size
        self._aux_empty_100 = (np.broadcast_to(self.aux_b, (1, 100, 1024)) + self.pos_emb[:, n + 150 : n + 250, :]).astype(np.float32)

    def project_prefix_2views(self, vlm_features: np.ndarray, view1_feats: np.ndarray, domain_id: int) -> np.ndarray:
        """Optimized exact prefix projection skipping matmul on 100 zero-padded aux tokens."""
        n = self.chunk_size
        vlm_p = vlm_features @ self.vlm_w_t + self.vlm_b + self.pos_emb[:, n : n + 100, :]
        aux1_p = view1_feats @ self.aux_w_t + self.aux_b + self.pos_emb[:, n + 100 : n + 150, :]
        soft = self.soft_hub[domain_id].reshape(1, -1, 1024)
        return np.concatenate([vlm_p, aux1_p, self._aux_empty_100, soft], axis=1).astype(np.float32)

    def project_in(self, x_t: np.ndarray, proprio: np.ndarray, t: float, domain_id: int) -> np.ndarray:
        p = np.array(proprio, dtype=np.float32, copy=True).reshape(1, self.dim_action)
        x = np.array(x_t, dtype=np.float32, copy=True).reshape(1, self.chunk_size, self.dim_action)
        for idx in self.gripper_idx:
            p[..., idx] = 0.0
            x[..., idx] = 0.0
        n = self.chunk_size
        args = float(t) * self._freqs
        t_emb = np.concatenate([np.cos(args), np.sin(args)], axis=-1).astype(np.float32)
        t_tokens = np.broadcast_to(t_emb.reshape(1, 1, 32), (1, n, 32))
        p_tokens = np.broadcast_to(p[:, None, :], (1, n, self.dim_action))
        act_tokens = np.concatenate([x, p_tokens, t_tokens], axis=-1)
        w_enc = self.enc_fc[domain_id].reshape(self.dim_action * 2 + 32, 1024)
        b_enc = self.enc_b[domain_id].reshape(1, 1024)
        return (act_tokens @ w_enc + b_enc + self.pos_emb[:, :n, :]).astype(np.float32)

    def project_out_20(self, h_norm: np.ndarray, domain_id: int) -> np.ndarray:
        return (h_norm.astype(np.float32) @ self.dec_fc[domain_id].reshape(1024, self.dim_action) + self.dec_b[domain_id].reshape(1, self.dim_action)).astype(np.float32)

    def postprocess_ee6d(self, action: np.ndarray) -> np.ndarray:
        out = np.array(action, dtype=np.float32, copy=True)
        for idx in self.gripper_idx:
            if out.shape[-1] > idx:
                out[..., idx] = 1.0 / (1.0 + np.exp(-out[..., idx]))
        return out


def resolve_qnn_backend() -> str:
    if _ort_qnn is not None:
        return _ort_qnn.get_qnn_htp_path()
    return "/usr/lib/libQnnHtp.so"


def read_nsp_temps() -> dict:
    temps = {}
    for z in (5, 6, 7, 15, 16, 17):
        tp = Path(f"/sys/class/thermal/thermal_zone{z}/type")
        tv = Path(f"/sys/class/thermal/thermal_zone{z}/temp")
        try:
            if tp.exists() and tv.exists():
                temps[tp.read_text().strip()] = round(int(tv.read_text().strip()) / 1000.0, 1)
        except OSError:
            pass
    return temps


class XVLAOnboardEngine:
    def __init__(self, models_dir: Path):
        self.lock = threading.Lock()
        self.backend_path = resolve_qnn_backend()
        self.projector = XVLALiberoProjectorFull(models_dir / "xvla_libero_io_projector_weights.npz")
        self.word_embed = np.load(models_dir / "bart_word_embed_fp16.npy", mmap_mode="r")
        self.tok = Tokenizer.from_file(str(models_dir / "bart_tokenizer.json"))

        self.init_ms = {}
        self.sess_vis, self.init_ms["vision"] = self._load(models_dir / "xvla_libero_vision_w8a16_fin3_ctx.onnx", "Stage1A-DaViT")
        self.sess_bart, self.init_ms["bart"] = self._load(models_dir / "xvla_libero_bart_w8a16_fin3_ctx.onnx", "Stage1B-BART")
        self.sess_core, self.init_ms["core"] = self._load(models_dir / "xvla_libero_w8a16_fin3_ctx.onnx", "Stage2-DenoiseCore")

        # Warmup
        for _ in range(2):
            self.sess_vis.run(None, {"pixel_values": np.zeros((1, 3, 224, 224), np.float32)})
            self.sess_bart.run(None, {"merged_embeds": np.zeros((1, 100, 1024), np.float32)})
            self.sess_core.run(None, {"x": np.zeros((1, 30, 1024), np.float32), "context": np.zeros((1, 282, 1024), np.float32)})

        self.chunks_served = 0
        self.last_timings = None
        self.last_task = ""
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[xvla-app] Ready! All 3 Hexagon HTP v75 NPU sessions warmed up (init={sum(self.init_ms.values()):.1f} ms).", flush=True)

    def _load(self, path: Path, name: str):
        qnn_opts = {
            "backend_path": self.backend_path,
            "htp_performance_mode": "sustained_high_performance",
            "enable_htp_fp16_precision": "1",
            "htp_graph_finalization_optimization_mode": "3",
        }
        so = ort.SessionOptions()
        so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        so.log_severity_level = 3
        t0 = time.perf_counter()
        if _ort_qnn is not None and hasattr(so, "add_provider_for_devices"):
            devs = [d for d in ort.get_ep_devices() if d.ep_name == _ort_qnn.get_ep_name()]
            if not devs:
                raise RuntimeError("QNNExecutionProvider plugin device not discovered")
            so.add_provider_for_devices(devs, qnn_opts)
            sess = ort.InferenceSession(str(path), sess_options=so)
        else:
            sess = ort.InferenceSession(str(path), so, providers=[("QNNExecutionProvider", qnn_opts)])
        ms = (time.perf_counter() - t0) * 1000.0
        print(f"[xvla-app] {name} loaded in {ms:.1f} ms ({path.name}, EPs={sess.get_providers()})", flush=True)
        return sess, ms

    def infer_chunk(self, v0_u8, v1_u8, task_text: str, eef_pos, eef_mat, x1=None, domain_id: int = 3, steps: int = 10, flip_view0: bool = True):
        with self.lock:
            t0 = time.perf_counter()
            if x1 is None:
                x1 = np.random.randn(1, 30, 20).astype(np.float32)
            pv0, pv1 = preprocess_raw_images(v0_u8, v1_u8, flip_view0=flip_view0)
            ids = tokenize_bart(self.tok, task_text, max_length=50)
            txt_e = self.word_embed[ids].astype(np.float32)[None, :, :]
            prop = preprocess_raw_proprio(eef_pos, eef_mat)
            t1 = time.perf_counter()

            f0 = self.sess_vis.run(None, {"pixel_values": pv0})[0]
            f1 = self.sess_vis.run(None, {"pixel_values": pv1})[0]
            t2 = time.perf_counter()

            vlm = self.sess_bart.run(None, {"merged_embeds": np.concatenate([f0, txt_e], axis=1)})[0]
            t3 = time.perf_counter()

            ctx = self.projector.project_prefix_2views(vlm, f1, domain_id)
            t4 = time.perf_counter()

            act = np.zeros_like(x1)
            for s in range(steps, 0, -1):
                tv = s / steps
                x_t = x1 * tv + act * (1.0 - tv)
                x_in = self.projector.project_in(x_t, prop, tv, domain_id)
                h = self.sess_core.run(None, {"x": x_in, "context": ctx})[0]
                act = self.projector.project_out_20(h, domain_id)
            ee6d = self.projector.postprocess_ee6d(act)[0]
            env7 = ee6d_to_libero7(ee6d).astype(np.float32)
            t5 = time.perf_counter()

            timings = {
                "pre_ms": round((t1 - t0) * 1000.0, 2),
                "vision_2v_ms": round((t2 - t1) * 1000.0, 2),
                "bart_ms": round((t3 - t2) * 1000.0, 2),
                "proj_ms": round((t4 - t3) * 1000.0, 2),
                "core10_ms": round((t5 - t4) * 1000.0, 2),
                "total_ms": round((t5 - t0) * 1000.0, 2),
            }
            self.chunks_served += 1
            self.last_timings = timings
            self.last_task = task_text
            print(
                f"[xvla-app] chunk #{self.chunks_served}: total={timings['total_ms']:.1f}ms "
                f"(pre={timings['pre_ms']:.1f}, vis2={timings['vision_2v_ms']:.1f}, "
                f"bart={timings['bart_ms']:.1f}, proj={timings['proj_ms']:.1f}, core10={timings['core10_ms']:.1f})",
                flush=True,
            )
            return env7, timings

    def status_dict(self) -> dict:
        return {
            "ok": True,
            "mode": "full-onboard-stage1+stage2",
            "ort_version": ort.__version__,
            "backend_path": self.backend_path,
            "init_ms": {k: round(v, 1) for k, v in self.init_ms.items()},
            "providers": {
                "vision": self.sess_vis.get_providers(),
                "bart": self.sess_bart.get_providers(),
                "core": self.sess_core.get_providers(),
            },
            "chunks_served": self.chunks_served,
            "last_timings": self.last_timings,
            "last_task": self.last_task,
            "nsp_temps_c": read_nsp_temps(),
            "started_at": self.started_at,
        }


# ---------------- TCP Binary RPC Server (Port 8766) ----------------
def recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    mv = memoryview(buf)
    got = 0
    while got < n:
        r = conn.recv_into(mv[got:], n - got)
        if r == 0:
            raise EOFError("peer closed")
        got += r
    return bytes(buf)


def send_frame(conn: socket.socket, header: dict, payload: bytes = b""):
    hb = json.dumps(header).encode("utf-8")
    conn.sendall(struct.pack("<II", len(hb), len(payload)))
    conn.sendall(hb)
    if payload:
        conn.sendall(payload)


def recv_frame(conn: socket.socket):
    hl, pl = struct.unpack("<II", recv_exact(conn, 8))
    hdr = json.loads(recv_exact(conn, hl).decode("utf-8"))
    pay = recv_exact(conn, pl) if pl else b""
    return hdr, pay


def run_tcp_server(engine: XVLAOnboardEngine, port: int = 8766):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(4)
    print(f"[xvla-app] TCP NPU RPC listening on 0.0.0.0:{port}", flush=True)
    while True:
        conn, addr = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"[xvla-app] TCP client connected: {addr}", flush=True)
        try:
            while True:
                hdr, pay = recv_frame(conn)
                cmd = hdr.get("cmd")
                if cmd == "ping":
                    send_frame(conn, engine.status_dict())
                elif cmd == "infer_e2e":
                    v0_sh = tuple(hdr["view0_shape"])
                    v1_sh = tuple(hdr["view1_shape"])
                    n0, n1 = int(np.prod(v0_sh)), int(np.prod(v1_sh))
                    off = 0
                    v0_u8 = np.frombuffer(pay, dtype=np.uint8, count=n0, offset=off).reshape(v0_sh)
                    off += n0
                    v1_u8 = np.frombuffer(pay, dtype=np.uint8, count=n1, offset=off).reshape(v1_sh)
                    off += n1
                    eef_pos = np.frombuffer(pay, dtype=np.float32, count=3, offset=off).copy()
                    off += 12
                    eef_mat = np.frombuffer(pay, dtype=np.float32, count=9, offset=off).reshape(3, 3).copy()
                    off += 36
                    x1 = np.frombuffer(pay, dtype=np.float32, count=600, offset=off).reshape(1, 30, 20).copy() if hdr.get("has_noise") else None
                    env7, timings = engine.infer_chunk(
                        v0_u8, v1_u8, hdr["task_text"], eef_pos, eef_mat, x1=x1,
                        domain_id=int(hdr.get("domain_id", 3)), steps=int(hdr.get("steps", 10)),
                        flip_view0=bool(hdr.get("flip_view0", True)),
                    )
                    send_frame(conn, {"ok": True, "shape": list(env7.shape), "timings": timings}, env7.tobytes())
                else:
                    send_frame(conn, {"ok": False, "error": f"unknown cmd: {cmd}"})
        except EOFError:
            print(f"[xvla-app] TCP client disconnected: {addr}", flush=True)
        except Exception as e:
            print(f"[xvla-app] TCP error ({addr}): {e}", flush=True)
            try:
                send_frame(conn, {"ok": False, "error": str(e)})
            except Exception:
                pass
        finally:
            conn.close()


# ---------------- Live Web Dashboard (Port 8080) ----------------
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>X-VLA LIBERO Hexagon HTP NPU</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }
  .wrap { max-width: 920px; margin: 0 auto; }
  h1 { margin: 0 0 6px; font-size: 22px; color: #38bdf8; }
  .sub { color: #94a3b8; font-size: 13px; margin-bottom: 20px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; margin-bottom: 18px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px; }
  .k { font-size: 11px; text-transform: uppercase; color: #94a3b8; letter-spacing: 0.05em; }
  .v { font-size: 22px; font-weight: 700; margin-top: 4px; color: #f8fafc; }
  .ok { color: #4ade80; }
  button { background: #0284c7; color: #fff; border: 0; border-radius: 8px; padding: 10px 18px; font-size: 14px; font-weight: 600; cursor: pointer; }
  button:hover { background: #0369a1; }
  button:disabled { opacity: 0.5; cursor: wait; }
  pre { background: #020617; border: 1px solid #1e293b; border-radius: 8px; padding: 12px; font-size: 12px; overflow-x: auto; color: #cbd5e1; }
</style></head><body><div class="wrap">
  <h1>X-VLA LIBERO — Full On-Board Hexagon HTP v75 NPU</h1>
  <div class="sub">Stage 1A DaViT (3820/3820) + Stage 1B BART (1372/1372) + Stage 2 Denoise Core (2551/2551) | Zero CPU Fallback | TCP RPC :8766</div>
  <div class="grid">
    <div class="card"><div class="k">NPU Status</div><div class="v ok" id="ep">Loading...</div></div>
    <div class="card"><div class="k">Chunks Served</div><div class="v" id="chunks">0</div></div>
    <div class="card"><div class="k">Last E2E Chunk</div><div class="v" id="total">-- ms</div></div>
    <div class="card"><div class="k">NSP Peak Temp</div><div class="v" id="temp">-- C</div></div>
  </div>
  <div style="margin-bottom:14px;">
    <button id="benchBtn" onclick="runBench()">Run 10-Chunk NPU Stress Test (~3.6s)</button>
    <span id="benchMsg" style="margin-left:12px;font-size:13px;color:#94a3b8;"></span>
  </div>
  <pre id="raw">Fetching status...</pre>
</div>
<script>
async function poll() {
  try {
    const r = await fetch('/api/status'); const d = await r.json();
    document.getElementById('ep').textContent = d.providers.core[0] === 'QNNExecutionProvider' ? 'HTP v75 ACTIVE' : d.providers.core[0];
    document.getElementById('chunks').textContent = d.chunks_served;
    document.getElementById('total').textContent = d.last_timings ? d.last_timings.total_ms.toFixed(1) + ' ms' : '-- ms';
    const ts = Object.values(d.nsp_temps_c || {});
    document.getElementById('temp').textContent = ts.length ? Math.max(...ts).toFixed(1) + ' C' : 'n/a';
    document.getElementById('raw').textContent = JSON.stringify(d, null, 2);
  } catch (e) {}
}
async function runBench() {
  const b = document.getElementById('benchBtn'); const m = document.getElementById('benchMsg');
  b.disabled = true; m.textContent = 'Running 10 full E2E chunks on Hexagon HTP v75...';
  try {
    const r = await fetch('/api/benchmark?n=10', {method: 'POST'}); const d = await r.json();
    m.textContent = `Done: 10 chunks avg ${d.mean_total_ms.toFixed(1)} ms (${(1000/d.mean_total_ms).toFixed(2)} chunks/s, NPU ${d.mean_npu_ms.toFixed(1)} ms)`;
  } catch (e) { m.textContent = 'Error: ' + e; }
  b.disabled = false; poll();
}
poll(); setInterval(poll, 1500);
</script></body></html>"""


def make_http_handler(engine: XVLAOnboardEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _json(self, obj, code=200):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/index"):
                data = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path.startswith("/api/status"):
                self._json(engine.status_dict())
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            if self.path.startswith("/api/benchmark"):
                n = 10
                if "n=" in self.path:
                    try:
                        n = max(1, min(50, int(self.path.split("n=")[1].split("&")[0])))
                    except ValueError:
                        pass
                v0 = np.zeros((224, 224, 3), dtype=np.uint8)
                v1 = np.zeros((224, 224, 3), dtype=np.uint8)
                pos = np.zeros(3, dtype=np.float32)
                mat = np.eye(3, dtype=np.float32)
                totals, npus = [], []
                for _ in range(n):
                    _, tm = engine.infer_chunk(v0, v1, "pick up the black bowl and place it on the plate", pos, mat)
                    totals.append(tm["total_ms"])
                    npus.append(tm["vision_2v_ms"] + tm["bart_ms"] + tm["core10_ms"])
                self._json({
                    "ok": True,
                    "chunks": n,
                    "mean_total_ms": float(np.mean(totals)),
                    "mean_npu_ms": float(np.mean(npus)),
                    "min_total_ms": float(np.min(totals)),
                    "max_total_ms": float(np.max(totals)),
                })
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def main():
    print(f"[xvla-app] Starting X-VLA LIBERO NPU App (APP_DIR={APP_DIR}, ort={ort.__version__})...", flush=True)
    engine = XVLAOnboardEngine(MODELS_DIR)
    http_srv = ThreadingHTTPServer(("0.0.0.0", 8080), make_http_handler(engine))
    t_http = threading.Thread(target=http_srv.serve_forever, daemon=True)
    t_http.start()
    print("[xvla-app] Web dashboard listening on http://0.0.0.0:8080", flush=True)
    run_tcp_server(engine, port=8766)


if __name__ == "__main__":
    main()
