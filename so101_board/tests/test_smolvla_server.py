"""Unit tests for so101_board.smolvla_server (fake runner, no ONNX/QNN needed)."""
from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pytest

from so101_board.smolvla_server import create_server


@dataclass
class FakeResult:
    actions_rad: np.ndarray
    actions_native: np.ndarray
    timings_ms: dict[str, float]
    io: dict


class FakeRunner:
    core_provider = "QNNExecutionProvider"

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.calls: list[dict] = []
        self.active = 0
        self.max_active = 0
        self._guard = threading.Lock()

    def describe(self) -> dict:
        return {"prefix": "prefix_fp16.onnx", "core": "denoise_core_w8a16_htp_v2.onnx", "core_provider": self.core_provider}

    def infer(self, wrist, overhead, joints_rad, task, *, noise=None, keep_io=False):
        with self._guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay_s:
                time.sleep(self.delay_s)
            self.calls.append({"wrist": wrist, "overhead": overhead, "joints": list(joints_rad), "task": task, "noise": noise})
            base = np.asarray(joints_rad, dtype=np.float64)[None, :]
            steps = np.linspace(0.01, 0.5, 50)[:, None] * np.array([[1.0, 0.0, 0.0, 0.0, 0.0, 0.0]])
            actions = base + steps
            return FakeResult(
                actions_rad=actions,
                actions_native=actions * 10.0,
                timings_ms={"preprocess": 5.0, "prefix": 120.0, "core": 280.0, "postprocess": 1.0, "total": 406.0},
                io={},
            )
        finally:
            with self._guard:
                self.active -= 1


@pytest.fixture
def live_server():
    runner = FakeRunner()
    srv = create_server("127.0.0.1", 0, runner)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}", runner
    srv.shutdown()
    srv.server_close()


def _req(url: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _sample_payload(**overrides):
    jpeg = base64.b64encode(b"\xff\xd8fake\xff\xd9").decode("ascii")
    payload = {
        "overhead_jpeg_b64": jpeg,
        "wrist_jpeg_b64": jpeg,
        "joint_positions_rad": [0.0, -0.2, 0.3, 0.4, 0.0, 0.1],
        "task": "pick the red ball and put it in the box",
        "k": 15,
        "seed": 7,
    }
    payload.update(overrides)
    return payload


def test_status_and_infer_happy_path(live_server):
    base_url, runner = live_server
    code, status = _req(f"{base_url}/api/status")
    assert code == 200
    assert status["ok"] is True
    assert status["model"] == "smolvla-w8a16"
    assert status["core_provider"] == "QNNExecutionProvider"
    assert status["chunks_served"] == 0

    code, reply = _req(f"{base_url}/api/infer", _sample_payload())
    assert code == 200
    assert reply["ok"] is True
    assert len(reply["actions_rad"]) == 15
    assert len(reply["actions_rad"][0]) == 6
    assert reply["timings_ms"]["total"] == 406.0
    assert reply["chunks_served"] == 1
    assert runner.calls[0]["task"] == "pick the red ball and put it in the box"
    assert runner.calls[0]["noise"].shape == (1, 50, 32)

    code, status2 = _req(f"{base_url}/api/status")
    assert code == 200 and status2["chunks_served"] == 1
    assert status2["last_task"] == "pick the red ball and put it in the box"


@pytest.mark.parametrize(
    "bad",
    [
        {"overhead_jpeg_b64": ""},
        {"wrist_jpeg_b64": "!!!not-base64!!!"},
        {"joint_positions_rad": [0.0] * 5},
        {"task": "   "},
        {"k": 0},
        {"k": 51},
        {"seed": -1},
    ],
)
def test_infer_rejects_bad_payloads(live_server, bad):
    base_url, _ = live_server
    code, reply = _req(f"{base_url}/api/infer", _sample_payload(**bad))
    assert code == 400 and reply["ok"] is False


def test_concurrent_requests_are_serialized():
    runner = FakeRunner(delay_s=0.1)
    srv = create_server("127.0.0.1", 0, runner)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        results = []

        def call():
            results.append(_req(f"http://127.0.0.1:{port}/api/infer", _sample_payload(k=5)))

        threads = [threading.Thread(target=call) for _ in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert all(code == 200 for code, _ in results)
        assert runner.max_active == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_usb_tunnel_status_does_not_block_behind_slow_infer():
    """WinRelay must serve GET /api/status concurrently while POST /api/infer is in flight."""
    import sys

    from so101_board.usb_tunnel import WinRelay

    runner = FakeRunner(delay_s=2.0)
    srv = create_server("127.0.0.1", 0, runner)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    relay = WinRelay(sys.executable, port, max_workers=2)
    try:
        infer_out: list[tuple[int, bytes, float]] = []
        body = json.dumps(_sample_payload(k=4)).encode("utf-8")

        def run_infer():
            code, raw = relay.forward("POST", "/api/infer", body, timeout=5.0)
            infer_out.append((code, raw, time.monotonic()))

        th = threading.Thread(target=run_infer)
        th.start()
        time.sleep(0.15)  # let POST /api/infer enter the slow server handler

        status_code, status_raw = relay.forward("GET", "/api/status", None, timeout=2.0)
        status_done_at = time.monotonic()

        th.join(timeout=5.0)
        assert status_code == 200
        assert json.loads(status_raw.decode("utf-8"))["ok"] is True
        assert infer_out and infer_out[0][0] == 200
        assert status_done_at < infer_out[0][2], "GET /api/status did not complete before slow POST /api/infer"
    finally:
        relay.close()
        srv.shutdown()
        srv.server_close()


def test_usb_tunnel_raw_tcp_binary_framing_is_bit_exact():
    """Raw TCP relay (used for X-VLA :8766) must preserve binary frames with CR/LF/NUL/0x1a bytes."""
    import socket
    import socketserver
    import struct
    import sys

    from so101_board.usb_tunnel import ReusableTCPServer, make_tcp_handler

    frame_fmt = struct.Struct("<II")

    class EchoFrameHandler(socketserver.BaseRequestHandler):
        def handle(self):
            while True:
                hdr_raw = b""
                while len(hdr_raw) < frame_fmt.size:
                    chunk = self.request.recv(frame_fmt.size - len(hdr_raw))
                    if not chunk:
                        return
                    hdr_raw += chunk
                hlen, plen = frame_fmt.unpack(hdr_raw)
                body = b""
                while len(body) < hlen + plen:
                    chunk = self.request.recv(hlen + plen - len(body))
                    if not chunk:
                        return
                    body += chunk
                self.request.sendall(frame_fmt.pack(hlen, plen) + body)

    target = ReusableTCPServer(("127.0.0.1", 0), EchoFrameHandler)
    target_port = target.server_address[1]
    t_target = threading.Thread(target=target.serve_forever, daemon=True)
    t_target.start()

    proxy = ReusableTCPServer(("127.0.0.1", 0), make_tcp_handler(sys.executable, target_port))
    proxy_port = proxy.server_address[1]
    t_proxy = threading.Thread(target=proxy.serve_forever, daemon=True)
    t_proxy.start()

    try:
        header = b'{"cmd":"infer_e2e","ok":true}'
        # Include CR, LF, NUL, and Ctrl-Z (0x1a) to verify O_BINARY preservation.
        payload = bytes(range(256)) * 8 + b"\r\n\x00\x1a\xff"
        wire = frame_fmt.pack(len(header), len(payload)) + header + payload
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5.0) as sock:
            sock.sendall(wire)
            got = bytearray()
            while len(got) < len(wire):
                chunk = sock.recv(65536)
                assert chunk, "unexpected EOF"
                got.extend(chunk)
        assert bytes(got) == wire
    finally:
        proxy.shutdown()
        proxy.server_close()
        target.shutdown()
        target.server_close()


def test_config_native_radian_preserves_negative_gripper_and_legacy_clips(tmp_path):
    """Native-radian configs must not clip negative SO-101 gripper radians; legacy 0-100 configs keep clipping."""
    from so101_board.smolvla_runner import Config

    base = {
        "joint_names": ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"],
        "action_norm": {"source": "test", "mean": [0.0] * 6, "std": [1.0] * 6},
        "state_norm": {"source": "test", "mean": [0.0] * 6, "std": [1.0] * 6},
    }
    rad_cfg_path = tmp_path / "rad.json"
    rad_cfg_path.write_text(json.dumps({
        **base,
        "calibration": {"source": "native", "zero_rad": [0.0] * 6, "rad_per_unit": [1.0] * 6},
    }), encoding="utf-8")
    rad_cfg = Config.load(rad_cfg_path)
    assert rad_cfg.gripper_clip is None
    q_in = np.array([0.1, -0.2, 0.3, 0.4, -0.5, -0.12])
    np.testing.assert_allclose(rad_cfg.rad_to_native(q_in), q_in)

    leg_cfg_path = tmp_path / "legacy.json"
    leg_cfg_path.write_text(json.dumps({
        **base,
        "calibration": {"source": "legacy", "zero_rad": [0.0] * 6, "rad_per_unit": [0.01745] * 5 + [0.0095]},
    }), encoding="utf-8")
    leg_cfg = Config.load(leg_cfg_path)
    assert leg_cfg.gripper_clip == (0.0, 100.0)
    assert leg_cfg.rad_to_native(q_in)[5] == 0.0


def test_server_reloads_runner_on_transient_qnn_error():
    """ServerState must reload the runner and retry once on a transient QNN Error 1100."""
    from so101_board.smolvla_server import ServerState

    class FlakyRunner(FakeRunner):
        def infer(self, *args, **kwargs):
            raise RuntimeError("QNN graph execute error. Error code: 1100")

    reloads = {"n": 0}

    def rebuild():
        reloads["n"] += 1
        return FakeRunner()

    st = ServerState(FlakyRunner(), reload_runner=rebuild)
    out = st.infer(_sample_payload(k=4))
    assert out["ok"] is True
    assert len(out["actions_rad"]) == 4
    assert reloads["n"] == 1
    assert st.reloads == 1
