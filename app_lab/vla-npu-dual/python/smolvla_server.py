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
import multiprocessing as mp
import signal
import sys
import threading
import time
from types import SimpleNamespace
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
    # In the App Lab container, use the HTP backend bundled with the onnxruntime-qnn plugin (same as X-VLA),
    # so the QNN libraries all come from one SDK version.
    try:
        import onnxruntime_qnn

        bundled = onnxruntime_qnn.get_qnn_htp_path()
        if bundled and Path(bundled).is_file():
            return str(bundled)
    except Exception:
        pass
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
    def __init__(
        self,
        runner: Any,
        model_name: str = "smolvla-w8a16",
        reload_runner: Any = None,
    ) -> None:
        self.runner = runner
        self.model_name = model_name
        self._reload_runner = reload_runner
        self.lock = threading.Lock()
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        self.chunks_served = 0
        self.reloads = 0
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
            "reloads": self.reloads,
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
            try:
                result = self.runner.infer(wrist, overhead, joints_f, task, noise=noise)
            except Exception as exc:
                msg = str(exc)
                if self._reload_runner is not None and ("QNN" in msg or "1100" in msg):
                    print(f"[smolvla_server] Transient QNN error ({msg[:120]}); reloading cached HTP contexts...", flush=True)
                    self.runner = None
                    import gc
                    gc.collect()
                    self.runner = self._reload_runner()
                    self.description = self.runner.describe() if hasattr(self.runner, "describe") else {}
                    self.reloads += 1
                    result = self.runner.infer(wrist, overhead, joints_f, task, noise=noise)
                else:
                    raise
            actions = np.asarray(result.actions_rad, dtype=np.float64)[:k]
            if actions.ndim != 2 or actions.shape[1] != 6 or not np.isfinite(actions).all():
                raise RuntimeError("Runner returned invalid action shape or non-finite values")
            timings = {str(key): round(float(val), 1) for key, val in dict(result.timings_ms).items()}
            self.chunks_served += 1
            self.last_task = task
            self.last_timings_ms = timings
            served = self.chunks_served
            print(
                f"[smolvla-app] chunk #{served}: total={timings.get('total', 0.0):.1f}ms "
                f"(pre={timings.get('preprocess', 0.0):.1f}, prefix={timings.get('prefix', 0.0):.1f}, "
                f"core10={timings.get('core', 0.0):.1f}, post={timings.get('postprocess', 0.0):.1f}) "
                f"task={task!r}",
                flush=True,
            )

        return {
            "ok": True,
            "actions_rad": [[round(float(x), 6) for x in row] for row in actions],
            "timings_ms": timings,
            "chunks_served": served,
        }


def make_handler(state: ServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Each served chunk already prints one "[smolvla-app] chunk #N" line; skip HTTP access lines.
            pass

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
                print(f"[smolvla-app] bad request: {exc}", flush=True)
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                print(f"[smolvla-app] inference error: {type(exc).__name__}: {exc}", flush=True)
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    return Handler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(
    host: str,
    port: int,
    runner: Any,
    model_name: str = "smolvla-w8a16",
    reload_runner: Any = None,
) -> ReusableThreadingHTTPServer:
    state = ServerState(runner, model_name=model_name, reload_runner=reload_runner)
    server = ReusableThreadingHTTPServer((host, port), make_handler(state))
    server.state = state  # type: ignore[attr-defined]
    return server


def _qnn_worker_main(conn: Any, kwargs: dict[str, Any]) -> None:
    """Isolated child process owning QNN HTP sessions so recycling releases the FastRPC PD cleanly."""
    try:
        from smolvla_runner import Config, SmolVLARunner

        runner = SmolVLARunner(
            Path(kwargs["prefix_dir"]),
            Path(kwargs["core_dir"]),
            core_provider=kwargs["core_provider"],
            prefix_npu_dir=Path(kwargs["prefix_npu_dir"]) if kwargs.get("prefix_npu_dir") else None,
            config=Config.load(Path(kwargs["config"])),
            seed=int(kwargs["seed"]),
            threads=int(kwargs["threads"]),
            qnn_backend=kwargs["qnn_backend"],
        )
        conn.send({"ok": True, "describe": runner.describe()})
    except Exception as exc:  # noqa: BLE001
        conn.send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return

    while True:
        try:
            req = conn.recv()
        except EOFError:
            break
        if req is None:
            break
        try:
            res = runner.infer(
                req["wrist"],
                req["overhead"],
                req["joints_rad"],
                req["task"],
                noise=req["noise"],
            )
            conn.send({
                "ok": True,
                "actions_rad": np.asarray(res.actions_rad, dtype=np.float32),
                "timings_ms": dict(res.timings_ms),
            })
        except Exception as exc:  # noqa: BLE001
            conn.send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


class SubprocessRunner:
    """Runs SmolVLARunner in a dedicated child process and recycles its FastRPC PD cleanly."""

    def __init__(self, worker_kwargs: dict[str, Any], recycle_every: int = 45) -> None:
        self._kwargs = dict(worker_kwargs)
        self._recycle_every = max(0, int(recycle_every))
        self._ctx = mp.get_context("spawn")
        self._proc: Any = None
        self._conn: Any = None
        self._desc: dict[str, Any] = {}
        self._chunks_in_worker = 0
        self.reloads = 0
        self.prefix_provider = ""
        self.core_provider = ""
        self._start_worker()

    def _stop_worker(self) -> None:
        conn, proc = self._conn, self._proc
        self._conn = None
        self._proc = None
        if conn is not None:
            try:
                conn.send(None)
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
        if proc is not None:
            proc.join(timeout=3.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=2.0)

    def _start_worker(self) -> None:
        self._stop_worker()
        parent_conn, child_conn = self._ctx.Pipe(duplex=True)
        proc = self._ctx.Process(target=_qnn_worker_main, args=(child_conn, self._kwargs), daemon=True)
        proc.start()
        child_conn.close()
        if not parent_conn.poll(60.0):
            proc.terminate()
            raise RuntimeError("Timed out starting SmolVLA QNN worker subprocess")
        init = parent_conn.recv()
        if not init.get("ok"):
            proc.join(timeout=2.0)
            raise RuntimeError(f"SmolVLA QNN worker failed to start: {init.get('error')}")
        self._proc = proc
        self._conn = parent_conn
        self._desc = dict(init["describe"])
        self.prefix_provider = str(self._desc.get("prefix_provider", ""))
        self.core_provider = str(self._desc.get("core_provider", ""))
        self._chunks_in_worker = 0

    def describe(self) -> dict[str, Any]:
        return dict(self._desc)

    def close(self) -> None:
        self._stop_worker()

    def infer(self, wrist: Any, overhead: Any, joints_rad: Any, task: str, *, noise: Any = None) -> Any:
        if self._recycle_every and self._chunks_in_worker >= self._recycle_every:
            print(f"[smolvla_server] Proactively recycling QNN worker after {self._chunks_in_worker} chunks...", flush=True)
            self._start_worker()
            self.reloads += 1

        payload = {"wrist": wrist, "overhead": overhead, "joints_rad": joints_rad, "task": task, "noise": noise}
        for attempt in range(2):
            try:
                if self._conn is None or self._proc is None or not self._proc.is_alive():
                    self._start_worker()
                    self.reloads += 1
                self._conn.send(payload)
                if not self._conn.poll(30.0):
                    raise RuntimeError("QNN worker inference timed out after 30 s")
                reply = self._conn.recv()
                if reply.get("ok"):
                    self._chunks_in_worker += 1
                    return SimpleNamespace(actions_rad=reply["actions_rad"], timings_ms=reply["timings_ms"])
                raise RuntimeError(str(reply.get("error", "Unknown QNN worker error")))
            except Exception as exc:
                if attempt == 0:
                    print(f"[smolvla_server] Worker error ({str(exc)[:120]}); respawning QNN worker...", flush=True)
                    self._start_worker()
                    self.reloads += 1
                    continue
                raise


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
    parser.add_argument("--recycle-every", type=int, default=45, help="Recycle isolated QNN worker after N chunks (0=disable)")
    parser.add_argument("--no-isolate-worker", action="store_true", help="Run SmolVLARunner in-process instead of an isolated child")
    args = parser.parse_args(argv)

    from smolvla_runner import Config, SmolVLARunner

    prefix_dir, core_dir = find_model_dirs(args.model_root, args.prefix_dir, args.core_dir)
    qnn_backend = find_qnn_backend(args.qnn_backend)
    print(f"Loading SmolVLA ONNX (prefix={prefix_dir}, core={core_dir}, provider={args.core_provider}, qnn={qnn_backend})...", flush=True)
    t0 = time.perf_counter()

    if args.core_provider == "qnn" and not args.no_isolate_worker:
        runner: Any = SubprocessRunner(
            {
                "prefix_dir": str(prefix_dir),
                "core_dir": str(core_dir),
                "core_provider": args.core_provider,
                "prefix_npu_dir": str(args.prefix_npu_dir) if args.prefix_npu_dir else None,
                "config": str(args.config),
                "seed": args.seed,
                "threads": args.threads,
                "qnn_backend": qnn_backend,
            },
            recycle_every=args.recycle_every,
        )
        server = create_server(args.host, args.port, runner)
    else:
        def build_runner() -> Any:
            return SmolVLARunner(
                prefix_dir,
                core_dir,
                core_provider=args.core_provider,
                prefix_npu_dir=args.prefix_npu_dir,
                config=Config.load(args.config),
                seed=args.seed,
                threads=args.threads,
                qnn_backend=qnn_backend,
            )

        runner = build_runner()
        server = create_server(args.host, args.port, runner, reload_runner=build_runner)

    print(f"SmolVLA ready in {time.perf_counter() - t0:.1f} s: {json.dumps(runner.describe())}", flush=True)

    def shutdown(*_args: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)

    print(f"Listening on http://{args.host}:{args.port} (/api/status, /api/infer)", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if hasattr(runner, "close"):
            runner.close()


if __name__ == "__main__":
    main()
