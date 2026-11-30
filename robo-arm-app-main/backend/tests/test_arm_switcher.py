"""Tests for the unified multi-arm switcher (SO-101 <-> Franka Panda LIBERO)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.arm_manager import ArmSlot
from app.board_link import BoardLink
from app.libero_link import LiberoBoard, LiberoSim
from app.main import create_app, load_profiles, load_protocol
from app.settings import BACKEND_DIR, Settings
from app.sim_client import SimClient
from tests.conftest import BE, FAST, _Server
from tests.test_board_link import CMD as SO101_CMD, FakeBoardServerSim, FakeSmolBoard
from tests.test_libero_link import FakeBridge


def _make_multi_be(
    tmp_path: Path,
    *,
    default_arm: str = "so101",
    so101_sim_fake: FakeBoardServerSim | None = None,
    so101_board_fake: FakeSmolBoard | None = None,
    libero_fake: FakeBridge | None = None,
) -> tuple[BE, FakeBoardServerSim, FakeSmolBoard, FakeBridge, _Server, httpx.Client]:
    so101_sim_fake = so101_sim_fake or FakeBoardServerSim(finish_after_chunks=1)
    so101_board_fake = so101_board_fake or FakeSmolBoard()
    libero_fake = libero_fake or FakeBridge()

    settings = Settings(
        data_dir=tmp_path / "data",
        multi_arm=True,
        default_arm=default_arm,  # type: ignore[arg-type]
        board_url="http://board",
        board_chunk_k=10,
        **FAST,
    )
    so101_sim = SimClient(
        settings,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(so101_sim_fake.handle), base_url="http://sim"
        ),
    )
    so101_board = BoardLink(
        settings,
        so101_sim,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(so101_board_fake.ahandle), base_url="http://board"
        ),
    )
    panda_sim = LiberoSim(
        settings,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(libero_fake.handle), base_url="http://bridge"
        ),
    )
    panda_board = LiberoBoard(panda_sim)

    slots: dict[Any, ArmSlot] = {
        "so101": ArmSlot(
            id="so101",
            label="SO-101",
            sim=so101_sim,
            board=so101_board,
            protocol=load_protocol(BACKEND_DIR / "config" / "protocol.dev.json"),
            profiles=load_profiles(BACKEND_DIR / "config" / "profiles.so101-board.json"),
            driver="board",
            sim_link="real",
            board_link="real",
        ),
        "panda": ArmSlot(
            id="panda",
            label="Franka Panda",
            sim=panda_sim,
            board=panda_board,
            protocol=load_protocol(BACKEND_DIR / "config" / "protocol.libero.json"),
            profiles=load_profiles(BACKEND_DIR / "config" / "profiles.libero.json"),
            driver="board",
            sim_link="libero",
            board_link="libero",
        ),
    }

    app = create_app(settings, arm_slots=slots)
    server = _Server(app)
    server.start()
    url = f"http://127.0.0.1:{server.port}"
    http = httpx.Client(base_url=url, timeout=10)
    be = BE(url, f"ws://127.0.0.1:{server.port}/ws", http, so101_sim, so101_board, app, settings)  # type: ignore[arg-type]
    be.wait(lambda: be.core.state.sim_ok is True)
    return be, so101_sim_fake, so101_board_fake, libero_fake, server, http


@pytest.fixture
def make_multi_be(tmp_path: Path):
    cleanup: list[tuple[_Server, httpx.Client]] = []

    def factory(**kwargs: Any):
        be, s_sim, s_board, bridge, server, http = _make_multi_be(tmp_path, **kwargs)
        cleanup.append((server, http))
        return be, s_sim, s_board, bridge

    yield factory
    for server, http in cleanup:
        http.close()
        server.stop()


def test_switch_arms_updates_protocol_profiles_health_and_ws(make_multi_be):
    be, _, _, _ = make_multi_be()
    ws = be.ws()
    ws.status(lambda m: m["link"]["usb"] == "plugged")

    arms = be.http.get("/api/v1/arms").json()
    assert arms["active"] == "so101"
    assert arms["switchable"] is True
    assert [a["id"] for a in arms["arms"]] == ["so101", "panda"]

    assert be.http.get("/api/v1/protocol").json()["free_text"] is False
    assert [p["profile_id"] for p in be.http.get("/api/v1/profiles").json()["profiles"]] == [
        "smolvla-w8a16"
    ]
    assert be.http.get("/api/health").json()["arm"] == "so101"

    # Switch to Franka Panda (LIBERO)
    res = be.http.post("/api/v1/arm", json={"arm": "panda"})
    assert res.status_code == 200
    body = res.json()
    assert body["active"] == "panda"
    assert body["protocol"]["free_text"] is True
    assert [p["profile_id"] for p in body["profiles"]] == ["xvla-libero-w8a16"]

    # WebSocket receives arm_changed and updated status
    evt = ws.until(lambda m: m["type"] == "arm_changed" and m["arm"] == "panda", timeout=5)
    assert evt["arm"] == "panda"
    assert be.http.get("/api/health").json()["arm"] == "panda"
    assert be.http.get("/api/v1/protocol").json()["free_text"] is True
    assert [p["profile_id"] for p in be.http.get("/api/v1/profiles").json()["profiles"]] == [
        "xvla-libero-w8a16"
    ]

    # Switch back to SO-101
    res2 = be.http.post("/api/v1/arm", json={"arm": "so101"})
    assert res2.status_code == 200
    assert res2.json()["active"] == "so101"
    assert res2.json()["protocol"]["free_text"] is False
    ws.until(lambda m: m["type"] == "arm_changed" and m["arm"] == "so101", timeout=5)
    assert [p["profile_id"] for p in be.http.get("/api/v1/profiles").json()["profiles"]] == [
        "smolvla-w8a16"
    ]
    ws.close()


def test_switch_arm_rejected_while_run_is_active_and_allowed_after_stop(make_multi_be):
    so101_sim = FakeBoardServerSim(finish_after_chunks=None)
    so101_board = FakeSmolBoard(infer_delay_s=0.15)
    be, _, _, _ = make_multi_be(so101_sim_fake=so101_sim, so101_board_fake=so101_board)
    ws = be.ws()
    ws.status(lambda m: m["link"]["usb"] == "plugged")

    ws.send({**SO101_CMD, "id": "c1"})
    assert ws.reply("c1")["type"] == "ack"
    ws.task("running")

    # Switching while running must return 409 Conflict
    blocked = be.http.post("/api/v1/arm", json={"arm": "panda"})
    assert blocked.status_code == 409
    assert be.http.get("/api/v1/arms").json()["active"] == "so101"

    # After STOP finishes the run, switching succeeds cleanly
    ws.send({"type": "stop", "id": "s1"})
    ws.until(lambda m: m["type"] == "stop_ack", timeout=5)
    be.wait(lambda: be.core.state.run is None, timeout=5)

    ok = be.http.post("/api/v1/arm", json={"arm": "panda"})
    assert ok.status_code == 200
    assert ok.json()["active"] == "panda"
    ws.close()


def test_unknown_arm_returns_404(make_multi_be):
    be, _, _, _ = make_multi_be()
    assert be.http.post("/api/v1/arm", json={"arm": "ur5"}).status_code == 404
    assert be.http.post("/api/v1/arm", json={"arm": 123}).status_code == 422
