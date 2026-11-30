"""Wiring: port 8001, the MuJoCo poll, the writer thread (spec 11).

Run with exactly one worker; the state lives in memory (rule 1):
    uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import Core, build_router
from .arm_manager import ArmId, ArmManager, ArmSlot
from .camera import CameraProxy
from .live import Hub
from .ports import BoardPort, SimPort
from .runner import Runner
from .settings import BACKEND_DIR, Settings, get_settings
from .state import SystemState
from .storage import Storage
from .validation import Profile, Protocol

log = logging.getLogger("so101")


def load_profiles(path: Path) -> dict[str, Profile]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data["profiles"] if isinstance(data, dict) else data
    profiles = [Profile(**{k: v for k, v in item.items() if not k.startswith("_")}) for item in items]
    return {p.profile_id: p for p in profiles}


def load_protocol(path: Path) -> Protocol:
    raw = path.read_bytes()
    return Protocol.from_dict(json.loads(raw), file_hash=hashlib.sha256(raw).hexdigest())


def _versions() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", *args], cwd=BACKEND_DIR, capture_output=True, text=True, timeout=5
            )
            return out.stdout.strip() or None if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    commit = git("rev-parse", "HEAD")
    lock = BACKEND_DIR / "requirements.lock.txt"
    return {
        # FE and BE share one repo, so one commit names both.
        "backend_commit": commit,
        "fe_commit": commit,
        "dependency_lock_hash": (
            hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file() else None
        ),
        "hostname": socket.gethostname(),
    }


def build_ports(settings: Settings) -> tuple[SimPort, BoardPort]:
    """Fakes run in-process; MuJoCo is real with SO101_SIM_LINK=real; the board link is Phase 3."""
    if settings.sim_link == "mock":
        from tools.mock_sim import FakeSim

        sim: SimPort = FakeSim.from_env()
    elif settings.sim_link == "libero":
        from .libero_link import LiberoSim

        sim = LiberoSim(settings)
    else:
        from .sim_client import SimClient

        sim = SimClient(settings)
    if settings.board_link == "mock":
        from tools.mock_board import FakeBoard

        board: BoardPort = FakeBoard.from_env(sim)
    elif settings.board_link == "libero":
        from .libero_link import LiberoBoard

        board = LiberoBoard(sim)
    elif settings.board_link == "reference":
        from .reference_driver import ReferenceDriver

        board = ReferenceDriver(sim)
    else:
        from .board_link import BoardLink

        board = BoardLink(settings, sim)
    return sim, board


def _driver_name(board_link: str) -> str:
    return {"real": "board", "libero": "board"}.get(board_link, board_link)


def build_arm_slots(settings: Settings) -> tuple[dict[ArmId, ArmSlot], ArmId]:
    """Build both SO-101 and Franka Panda (LIBERO) slots for unified multi-arm mode."""
    from .board_link import BoardLink
    from .libero_link import LiberoBoard, LiberoSim
    from .sim_client import SimClient

    so101_sim = SimClient(settings)
    so101_board = BoardLink(settings, so101_sim)
    panda_sim = LiberoSim(settings)
    panda_board = LiberoBoard(panda_sim)
    slots: dict[ArmId, ArmSlot] = {
        "so101": ArmSlot(
            id="so101",
            label="SO-101",
            sim=so101_sim,
            board=so101_board,
            protocol=load_protocol(settings.so101_protocol_file),
            profiles=load_profiles(settings.so101_profiles_file),
            driver="board",
            sim_link="real",
            board_link="real",
        ),
        "panda": ArmSlot(
            id="panda",
            label="Franka Panda",
            sim=panda_sim,
            board=panda_board,
            protocol=load_protocol(settings.panda_protocol_file),
            profiles=load_profiles(settings.panda_profiles_file),
            driver="board",
            sim_link="libero",
            board_link="libero",
        ),
    }
    return slots, settings.default_arm


def create_app(
    settings: Settings | None = None,
    sim: SimPort | None = None,
    board: BoardPort | None = None,
    arm_slots: dict[ArmId, ArmSlot] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if arm_slots is not None:
        slots = arm_slots
        active_id: ArmId = settings.default_arm if settings.default_arm in slots else next(iter(slots))
    elif settings.multi_arm and sim is None and board is None:
        slots, active_id = build_arm_slots(settings)
    else:
        if sim is None or board is None:
            default_sim, default_board = build_ports(settings)
            sim, board = sim or default_sim, board or default_board
        single_id: ArmId = "panda" if settings.sim_link == "libero" else "so101"
        slots = {
            single_id: ArmSlot(
                id=single_id,
                label="Franka Panda" if single_id == "panda" else "SO-101",
                sim=sim,
                board=board,
                protocol=load_protocol(settings.protocol_file),
                profiles=load_profiles(settings.profiles_file),
                driver=_driver_name(settings.board_link),
                sim_link=settings.sim_link,
                board_link=settings.board_link,
            )
        }
        active_id = single_id

    initial = slots[active_id]
    state = SystemState()
    storage = Storage(settings)
    hub = Hub(settings, state)
    runner = Runner(
        settings, state, storage, hub, initial.sim, initial.board,
        initial.profiles, initial.protocol,
    )  # fmt: skip
    state.driver = initial.driver
    camera = CameraProxy(settings, initial.sim, hub)
    arms = ArmManager(
        slots,
        active_id,
        state=state,
        storage=storage,
        hub=hub,
        runner=runner,
        camera=camera,
    )
    core = Core(settings, state, storage, hub, runner, camera, arms)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        storage.start()
        runner.versions = await asyncio.to_thread(_versions)
        await runner.startup()
        poll = asyncio.create_task(runner.poll_forever())
        hub.start()
        camera.start()
        log.info(
            "BE up: arm=%s multi_arm=%s sim=%s board=%s mode=%s",
            arms.active_id,
            arms.switchable,
            initial.sim_link,
            initial.board_link,
            settings.mode,
        )
        try:
            yield
        finally:
            poll.cancel()
            await asyncio.gather(poll, return_exceptions=True)
            await camera.stop()
            await runner.shutdown()
            await hub.stop()
            await storage.stop()
            await arms.aclose_all()

    app = FastAPI(title="SO-101 Backend", version="2.0", lifespan=lifespan)
    app.state.core = core
    # Needed while the FE runs from Vite on 5173; a build served from here needs none.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.include_router(build_router(core))
    if settings.fe_dist_dir.is_dir():
        # D16: one port for everything, and the FE can use relative addresses.
        app.mount("/", StaticFiles(directory=settings.fe_dist_dir, html=True), name="web")
    return app


def __getattr__(name: str) -> Any:
    # `uvicorn app.main:app` builds the app on first access; tests call create_app() instead.
    if name == "app":
        app = create_app()
        globals()["app"] = app
        return app
    raise AttributeError(name)
