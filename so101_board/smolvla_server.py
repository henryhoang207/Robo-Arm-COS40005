#!/usr/bin/env python3
"""Persistent HTTP inference server for SmolVLA SO-101 ONNX on Arduino VENTUNO Q.

Loads Stage 1 (`prefix_fp16.onnx`, CPU) and Stage 2 (`denoise_core_w8a16_*.onnx`, QNN HTP NPU)
once at startup and serves chunk requests over localhost (ADB forward) or LAN:

    GET  /api/status   board readiness, provider, chunk counter, last timings, NPU temps
    POST /api/infer    {overhead_jpeg_b64, wrist_jpeg_b64, joint_positions_rad, task, k?, seed?}
                       -> {ok, actions_rad, timings_ms, chunks_served}

Uses Python standard library HTTP only so it runs directly in the board's existing
`/home/arduino/onnx-qnn-experiment/venv/bin/python` environment with zero extra packages.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

MAX_BODY_BYTES = 16 * 1024 * 1024  # 16 MB ceiling for two base64 JPEGs + metadata
DEFAULT_MODEL_ROOTS = (
    Path("/home/arduino/smolvla_so101_models"),
    HERE / "ai",
    Path.home() / "smolvla_so101_models",
    Path.home(),
)
QNN_BACKEND_CANDIDATES = (
    "/usr/lib/libQnnHtp.so",
    "/usr/lib/aarch64-linux-gnu/libQnnHtp.so",
)


def find_qnn_backend(explicit: str | None = None) -> str:
    """Locate Qualcomm QNN HTP backend shared library on the board."""
    if explicit and Path(explicit).is_file():
        return explicit
    for cand in QNN_BACKEND_CANDIDATES:
        if Path(cand).is_file():
            return cand
    try:
        import onnxruntime as ort

        pkg_root = Path(ort.__file__).resolve().parent
        for hit in pkg_root.rglob("libQnnHtp.so"):
            return str(hit)
    except Exception:
        pass
    try:
        import onnxruntime_qnn

        pkg_root = Path(onnxruntime_qnn.__file__).resolve().parent
        for hit in pkg_root.rglob("libQnnHtp.so"):
            return str(hit)
    except Exception:
        pass
    return explicit or QNN_BACKEND_CANDIDATES[0]


def find_model_dirs(
    model_root: Path | None = None,
    prefix_dir: Path | None = None,
    core_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve (smolvla_prefix, smolvla_w8a16) directories."""
    if prefix_dir is not None and core_dir is not None:
        return prefix_dir, core_dir
    roots = (model_root,) if model_root is not None else DEFAULT_MODEL_ROOTS
    for root in roots:
        if root is None:
            continue
        p = prefix_dir or (root / "smolvla_prefix")
        c = core_dir or (root / "smolvla_w8a16")
        if p.is_dir() and c.is_dir():
            return p, c
    searched = ", ".join(str(r) for r in roots if r is not None)
    raise FileNotFoundError(f"Could not find smolvla_prefix/ and smolvla_w8a16/ under: {searched}")


def read_nsp_temps() -> dict[str, float]:
    """Best-effort Hexagon NSP / CPU thermal readings on Qualcomm Linux; empty elsewhere."""
    temps: dict[str, float] = {}
    thermal_root = Path("/sys/class/thermal")
    if not thermal_root.is_dir():
        return temps
    for zone in sorted(thermal_root.glob("thermal_zone*")):
        try:
            name = (zone / "type").read_text(encoding="utf-8").strip()
            if not (name.startswith("nsp-") or name.startswith("cpu-1-") or name.startswith("pmm86")):
                continue
            raw_milli = int((zone / "temp").read_text(encoding="utf-8").strip())
            temps[name] = round(raw_milli / 1000.0, 1)
        except OSError:
            continue
        except ValueError:
            continue
    return temps


class ServerState:
    def __init__(self, runner: Any, model_name: str = "smolvla-w8a16") -> None:
        self.runner = runner
        self.model_name = model_name
        self.lock = threading.Lock()
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        self.chunks_served = 0
        self.last_task: str | None = None
        self.last_timings_ms: dict[str, float] | None = None
        self.description = runner.describe() if hasattr(runner, "describe") else {}

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "model": self.model_name,
            "prefix_provider": getattr(self.runner, "prefix_provider", self.description.get("prefix_provider")),
            "core_provider": getattr(self.runner, "core_provider", self.description.get("core_provider")),
            "all_on_npu": bool(self.description.get("all_on_npu")),
            "chunks_served": self.chunks_served,
            "started_at": self.started_at,
            "last_task": self.last_task,
            "last_timings_ms": self.last_timings_ms,
            "nsp_temps_c": read_nsp_temps(),
            "runner": self.description,
        }

    def infer(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        overhead_b64 = payload.get("overhead_jpeg_b64")
        wrist_b64 = payload.get("wrist_jpeg_b64")
        if not isinstance(overhead_b64, str) or not overhead_b64:
            raise ValueError("overhead_jpeg_b64 must be a non-empty base64 string")
        if not isinstance(wrist_b64, str) or not wrist_b64:
            raise ValueError("wrist_jpeg_b64 must be a non-empty base64 string")
        try:
            overhead = base64.b64decode(overhead_b64, validate=True)
            wrist = base64.b64decode(wrist_b64, validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid base64 image payload: {exc}") from exc

        joints = payload.get("joint_positions_rad")
        if not isinstance(joints, list) or len(joints) != 6:
            raise ValueError("joint_positions_rad must be a list of 6 numbers")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in joints):
            raise ValueError("joint_positions_rad must contain 6 finite numbers")
        joints_f = [float(v) for v in joints]

        task = payload.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a non-empty string")
        task = task.strip()

        k = payload.get("k", 25)
        if type(k) is not int or not 1 <= k <= 50:
            raise ValueError("k must be an integer in [1, 50]")

        seed = payload.get("seed")
        if seed is not None and (type(seed) is not int or seed < 0):
            raise ValueError("seed must be a non-negative integer or null")

        noise = None
        if seed is not None:
            rng = np.random.default_rng(seed)
            noise = rng.standard_normal((1, 50, 32)).astype(np.float32)

        with self.lock:
            result = self.runner.infer(wrist, overhead, joints_f, task, noise=noise)
            actions = np.asarray(result.actions_rad, dtype=np.float64)[:k]
            if actions.ndim != 2 or actions.shape[1] != 6 or not np.isfinite(actions).all():
                raise RuntimeError("Runner returned invalid action shape or non-finite values")
            timings = {str(key): round(float(val), 1) for key, val in dict(result.timings_ms).items()}
            self.chunks_served += 1
            self.last_task = task
            self.last_timings_ms = timings
            served = self.chunks_served

        return {
            "ok": True,
            "actions_rad": [[round(float(x), 6) for x in row] for row in actions],
            "timings_ms": timings,
            "chunks_served": served,
        }


def make_handler(state: ServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            if not self.path.startswith("/api/status"):
                super().log_message(fmt, *args)

        def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(obj, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self) -> None:
            route = urlsplit(self.path).path
            if route == "/api/status":
                self._send_json(state.status(), 200)
                return
            self._send_json({"ok": False, "error": "not found"}, 404)

        def do_POST(self) -> None:
            route = urlsplit(self.path).path
            if route != "/api/infer":
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > MAX_BODY_BYTES:
                    raise ValueError(f"Invalid Content-Length: {size}")
                body = self.rfile.read(size)
                payload = json.loads(body.decode("utf-8"))
                reply = state.infer(payload)
                self._send_json(reply, 200)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    return Handler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(host: str, port: int, runner: Any, model_name: str = "smolvla-w8a16") -> ReusableThreadingHTTPServer:
    state = ServerState(runner, model_name=model_name)
    server = ReusableThreadingHTTPServer((host, port), make_handler(state))
    server.state = state  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="SmolVLA SO-101 ONNX HTTP inference server for VENTUNO Q")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--model-root", type=Path, default=None, help="Directory holding smolvla_prefix/ and smolvla_w8a16/")
    parser.add_argument("--prefix-dir", type=Path, default=None)
    parser.add_argument("--prefix-npu-dir", type=Path, default=None)
    parser.add_argument("--core-dir", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=HERE / "smolvla_config.json")
    parser.add_argument("--core-provider", choices=("qnn", "cpu"), default="qnn")
    parser.add_argument("--qnn-backend", default=None)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    from smolvla_runner import Config, SmolVLARunner

    prefix_dir, core_dir = find_model_dirs(args.model_root, args.prefix_dir, args.core_dir)
    qnn_backend = find_qnn_backend(args.qnn_backend)
    print(f"Loading SmolVLA ONNX (prefix={prefix_dir}, core={core_dir}, provider={args.core_provider}, qnn={qnn_backend})...", flush=True)
    t0 = time.perf_counter()
    runner = SmolVLARunner(
        prefix_dir,
        core_dir,
        core_provider=args.core_provider,
        prefix_npu_dir=args.prefix_npu_dir,
        config=Config.load(args.config),
        seed=args.seed,
        threads=args.threads,
        qnn_backend=qnn_backend,
    )
    print(f"SmolVLA ready in {time.perf_counter() - t0:.1f} s: {json.dumps(runner.describe())}", flush=True)

    server = create_server(args.host, args.port, runner)

    def shutdown(*_args: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)

    print(f"Listening on http://{args.host}:{args.port} (/api/status, /api/infer)", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
