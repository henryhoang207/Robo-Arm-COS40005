"""End-to-end tests for SO-101 BoardLink (`SO101_SIM_LINK=real`, `SO101_BOARD_LINK=real`).

Drives the real FastAPI backend against a fake `so101sim/board_server` (HTTP schema v2) and a
fake VENTUNO Q `smolvla_server.py` (`/api/status`, `/api/infer`) through httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.board_link import BoardLink, build_chunk
from app.main import create_app
from app.settings import BACKEND_DIR, Settings
from app.sim_client import SimClient
from tests.conftest import BE, FAST, _Server

JPEG = b"\xff\xd8fake-jpeg\xff\xd9"
JPEG_B64 = base64.b64encode(JPEG).decode("ascii")
LIMITS = [
    [-1.91986, 1.91986],
    [-1.74533, 1.74533],
    [-1.69, 1.69],
    [-1.65806, 1.65806],
    [-2.74385, 2.84121],
    [-0.17453, 1.74533],
]
CMD = {
    "type": "command",
    "text": "pick the red cube and put it in the box",
    "templateId": "pick_into_box",
    "params": {"object": "red_ball"},
    "profileId": "smolvla-w8a16",
}


class FakeBoardServerSim:
    """Mimics `so101sim/board_server/app.py --mode local` (schema v2)."""

    def __init__(self, finish_after_chunks: int | None = 2) -> None:
        self.finish_after_chunks = finish_after_chunks
        self.run_n = 1
        self.run_id = "sim-run-1"
        self.session_id = "sess-1"
        self.sim_time = 0.0
        self.joints = [0.0, -0.3, 0.4, 0.2, 0.0, 0.1]
        self.targets = list(self.joints)
        self.hold_latched = False
        self.fault: str | None = None
        self.status = "LOCAL_TEST"
        self.episode_status = "READY"
        self.episode_reason: str | None = None
        self.accepted_seq = -1
        self.applied_seq = -1
        self.completed_seq = -1
        self.chunks_received: list[dict[str, Any]] = []

    def _state(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "status": self.status,
            "mode": "local",
            "board_connected": False,
            "hold_latched": self.hold_latched,
            "fault": self.fault,
            "joint_names": [
                "shoulder_pan",
                "shoulder_lift",
                "elbow_flex",
                "wrist_flex",
                "wrist_roll",
                "gripper",
            ],
            "units": "radians",
            "joint_positions": list(self.joints),
            "target_positions": list(self.targets),
            "joint_limits": LIMITS,
            "sim_time": self.sim_time,
            "accepted_sequence": self.accepted_seq,
            "applied_sequence": self.applied_seq,
            "completed_sequence": self.completed_seq,
            "episode": {"status": self.episode_status, "reason": self.episode_reason},
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/api/state":
            return httpx.Response(200, json=self._state())
        if path == "/api/evaluation":
            return httpx.Response(
                200,
                json={
                    "run_id": self.run_id,
                    "sim_time": self.sim_time,
                    "episode": {"status": self.episode_status, "reason": self.episode_reason},
                },
            )
        if path == "/api/identity":
            return httpx.Response(200, json={"model_sha256": "abc123"})
        if path == "/api/observation":
            return httpx.Response(
                200,
                json={
                    "run_id": self.run_id,
                    "frame_id": len(self.chunks_received) + 1,
                    "sim_time": self.sim_time,
                    "stale": False,
                    "image_encoding": "jpeg/base64",
                    "joint_positions": list(self.joints),
                    "images": {"overhead": JPEG_B64, "wrist": JPEG_B64},
                },
            )
        if path.startswith("/api/camera/"):
            return httpx.Response(200, content=JPEG)
        if method == "POST":
            body = json.loads(request.content)
            if path == "/api/reset":
                self.run_n += 1
                self.run_id = f"sim-run-{self.run_n}"
                self.sim_time = 0.0
                self.hold_latched = False
                self.fault = None
                self.status = "LOCAL_TEST"
                self.episode_status = "READY"
                self.episode_reason = None
                self.accepted_seq = self.applied_seq = self.completed_seq = -1
                return httpx.Response(202, json={"type": "ACK", "run_id": self.run_id})
            if path == "/api/abort":
                self.hold_latched = True
                self.fault = "USER_ABORT"
                self.status = "HOLD"
                self.episode_status = "ABORTED"
                self.episode_reason = "USER_ABORT"
                return httpx.Response(202, json={"type": "ACK", "run_id": self.run_id})
            if path == "/api/resume":
                self.hold_latched = False
                self.fault = None
                self.status = "IDLE"
                return httpx.Response(202, json={"type": "ACK", "run_id": self.run_id})
            if path == "/api/action":
                if self.hold_latched:
                    return httpx.Response(400, json={"type": "REJECTED", "reason": "HOLD"})
                self.chunks_received.append(body)
                seq = int(body["sequence_id"])
                pts = body["points"]
                self.accepted_seq = self.applied_seq = self.completed_seq = seq
                self.targets = list(pts[-1]["joint_targets"])
                self.joints = list(self.targets)
                self.sim_time += float(pts[-1]["time_from_start"])
                self.status = "RUNNING"
                self.episode_status = "RUNNING"
                if (
                    self.finish_after_chunks is not None
                    and len(self.chunks_received) >= self.finish_after_chunks
                ):
                    self.episode_status = "SUCCESS"
                    self.episode_reason = "ball placed"
                return httpx.Response(202, json={"type": "ACK", "sequence_id": seq})
        return httpx.Response(404)


class FakeSmolBoard:
    """Mimics `so101_board/smolvla_server.py` on VENTUNO Q."""

    def __init__(self, reachable: bool = True, infer_delay_s: float = 0.0) -> None:
        self.reachable = reachable
        self.infer_delay_s = infer_delay_s
        self.infer_calls: list[dict[str, Any]] = []

    async def ahandle(self, request: httpx.Request) -> httpx.Response:
        if not self.reachable:
            raise httpx.ConnectError("board offline", request=request)
        if request.url.path == "/api/status":
            return httpx.Response(
                200,
                json={"ok": True, "model": "smolvla-w8a16", "core_provider": "QNNExecutionProvider"},
            )
        if request.url.path == "/api/infer":
            if self.infer_delay_s:
                await asyncio.sleep(self.infer_delay_s)
            body = json.loads(request.content)
            self.infer_calls.append(body)
            q = body["joint_positions_rad"]
            k = int(body.get("k", 25))
            actions = [[q[0] + 0.01 * (i + 1), q[1], q[2], q[3], q[4], q[5]] for i in range(k)]
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "actions_rad": actions,
                    "timings_ms": {"preprocess": 4.0, "prefix": 150.0, "core": 280.0, "total": 434.0},
                    "chunks_served": len(self.infer_calls),
                },
            )
        return httpx.Response(404)


def board_settings(tmp_path: Path, **over: Any) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        sim_link="real",
        board_link="real",
        board_url="http://board",
        board_chunk_k=10,
        protocol_file=BACKEND_DIR / "config" / "protocol.dev.json",
        profiles_file=BACKEND_DIR / "config" / "profiles.so101-board.json",
        **{**FAST, **over},
    )


@pytest.fixture
def make_board_be(tmp_path: Path):
    servers: list[tuple[_Server, httpx.Client]] = []

    def make(
        sim_fake: FakeBoardServerSim | None = None,
        board_fake: FakeSmolBoard | None = None,
        **over: Any,
    ) -> tuple[BE, FakeBoardServerSim, FakeSmolBoard]:
        sim_fake = sim_fake or FakeBoardServerSim()
        board_fake = board_fake or FakeSmolBoard()
        settings = board_settings(tmp_path, **over)
        sim_client = SimClient(
            settings,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(sim_fake.handle), base_url="http://sim"
            ),
        )
        board_link = BoardLink(
            settings,
            sim_client,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(board_fake.ahandle), base_url="http://board"
            ),
        )
        app = create_app(settings, sim=sim_client, board=board_link)
        server = _Server(app)
        server.start()
        url = f"http://127.0.0.1:{server.port}"
        http = httpx.Client(base_url=url, timeout=10)
        servers.append((server, http))
        be = BE(url, f"ws://127.0.0.1:{server.port}/ws", http, sim_client, board_link, app, settings)  # type: ignore[arg-type]
        be.wait(lambda: be.core.state.sim_ok is True)
        return be, sim_fake, board_fake

    yield make
    for server, http in servers:
        http.close()
        server.stop()


# --- unit tests for build_chunk ----------------------------------------------


def test_build_chunk_clamps_and_stretches_speeds():
    measured = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    actions = [
        [9.0, 0.0, 0.0, 0.0, 0.0, 0.0],   # huge jump + out of range: clamped & time-stretched
        [1.9, 0.0, 0.0, 0.0, 0.0, 0.5],
    ]
    points, clipped, dur = build_chunk(actions, measured, LIMITS)
    assert len(points) == 2
    assert clipped == 1
    assert points[0]["joint_targets"][0] < LIMITS[0][1]
    assert points[0]["time_from_start"] >= 1.9 / (0.9 * 2.0) - 0.01
    assert dur == points[-1]["time_from_start"]


def test_build_chunk_rejects_non_finite():
    with pytest.raises(ValueError):
        build_chunk([[float("nan"), 0, 0, 0, 0, 0]], [0] * 6, LIMITS)


# --- end-to-end through the real BE ------------------------------------------


def test_so101_board_link_drives_sim_and_streams_telemetry(make_board_be):
    be, sim_fake, board_fake = make_board_be(FakeBoardServerSim(finish_after_chunks=2))
    ws = be.ws()
    status = ws.status(lambda m: m["link"]["usb"] == "plugged")
    assert status["link"]["driver"] == "board"
    ws.send({**CMD, "id": "c1"})
    assert ws.reply("c1")["type"] == "ack"
    ws.task("running")
    done = ws.task("done", timeout=8)
    assert done["task"]["outcome"] == "success"
    assert len(board_fake.infer_calls) == 2
    assert len(sim_fake.chunks_received) == 2
    assert board_fake.infer_calls[0]["k"] == 10
    assert any(m["type"] == "telemetry" for m in ws.seen)
    assert any(m["type"] == "pipeline" and m["steps"].get("ai") == 434 for m in ws.seen)
    # After the run finishes, pipeline steps reset cleanly to {} on subsequent heartbeats.
    assert be.core.hub.pipeline_steps == {}
    ws.close()


def test_board_offline_blocks_command_until_server_returns(make_board_be):
    board_fake = FakeSmolBoard(reachable=False)
    be, _, _ = make_board_be(FakeBoardServerSim(), board_fake)
    ws = be.ws()
    # Before the board has ever connected, state.py reports link.usb == "unknown".
    ws.status(lambda m: m["link"]["usb"] == "unknown")
    ws.send({**CMD, "id": "c1"})
    assert ws.reply("c1")["code"] == "board_offline"

    board_fake.reachable = True
    ws.send({"type": "reconnect_usb", "id": "rec1"})
    assert ws.reply("rec1")["type"] == "ack"
    ws.status(lambda m: m["link"]["usb"] == "plugged")
    ws.close()


def test_stop_cancels_board_loop_with_zero_post_stop_chunks(make_board_be):
    sim_fake = FakeBoardServerSim(finish_after_chunks=None)
    board_fake = FakeSmolBoard(infer_delay_s=0.15)
    be, _, _ = make_board_be(sim_fake, board_fake)
    ws = be.ws()
    ws.status(lambda m: m["link"]["usb"] == "plugged")
    ws.send({**CMD, "id": "c1"})
    assert ws.reply("c1")["type"] == "ack"
    ws.task("running")
    be.wait(lambda: len(sim_fake.chunks_received) >= 1, timeout=5)
    assert be.core.hub.pipeline_steps == {"ai": 434}
    ws.send({"type": "stop", "id": "s1"})
    ws.until(lambda m: m["type"] == "stop_ack", timeout=5)
    assert be.core.hub.pipeline_steps == {}
    chunks_at_stop = len(sim_fake.chunks_received)
    import time

    time.sleep(0.4)
    assert len(sim_fake.chunks_received) == chunks_at_stop
    ws.close()


def test_slow_inference_exceeding_health_cache_does_not_drop_board(make_board_be, monkeypatch):
    """Regression: a chunk slower than HEALTH_CACHE_S must not trigger board_lost."""
    import app.board_link as bl

    monkeypatch.setattr(bl, "HEALTH_CACHE_S", 0.05)

    class BlockingStatusBoard(FakeSmolBoard):
        def __init__(self) -> None:
            super().__init__(reachable=True, infer_delay_s=0.35)
            self.in_infer = False
            self.status_calls_during_infer = 0

        async def ahandle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/status" and self.in_infer:
                self.status_calls_during_infer += 1
                raise httpx.ReadTimeout("simulated status probe timeout", request=request)
            if request.url.path == "/api/infer":
                self.in_infer = True
                try:
                    return await super().ahandle(request)
                finally:
                    self.in_infer = False
            return await super().ahandle(request)

    board_fake = BlockingStatusBoard()
    be, sim_fake, _ = make_board_be(
        FakeBoardServerSim(finish_after_chunks=1),
        board_fake,
        board_timeout_ms=100,
    )
    ws = be.ws()
    ws.status(lambda m: m["link"]["usb"] == "plugged")
    ws.send({**CMD, "id": "c1"})
    assert ws.reply("c1")["type"] == "ack"
    ws.task("running")
    done = ws.task("done", timeout=8)
    assert done["task"]["outcome"] == "success"
    assert len(sim_fake.chunks_received) == 1
    assert board_fake.status_calls_during_infer == 0
    ws.close()
