"""Runtime arm switcher for unified multi-arm mode (SO-101 <-> Franka Panda LIBERO).

Single process, single event loop: holds one ArmSlot per configured robot arm and swaps the
active SimPort / BoardPort / Protocol / Profiles cleanly whenever no run is in progress.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Literal

from .camera import CameraProxy
from .live import Hub
from .models_web import ArmChangedOut, PipelineOut
from .ports import BoardPort, SimPort
from .runner import Runner
from .state import SystemState
from .storage import Storage, now_ms
from .validation import Profile, Protocol

log = logging.getLogger("so101.arms")

ArmId = Literal["so101", "panda"]


@dataclass
class ArmSlot:
    id: ArmId
    label: str
    sim: SimPort
    board: BoardPort
    protocol: Protocol
    profiles: dict[str, Profile]
    driver: str
    sim_link: str
    board_link: str


class ArmBusyError(RuntimeError):
    """Raised when switching arms is requested while a run is active."""


class ArmManager:
    def __init__(
        self,
        slots: dict[ArmId, ArmSlot],
        active_id: ArmId,
        *,
        state: SystemState,
        storage: Storage,
        hub: Hub,
        runner: Runner,
        camera: CameraProxy,
    ) -> None:
        if active_id not in slots:
            raise ValueError(f"default arm {active_id!r} not in slots {list(slots)}")
        self.slots: dict[ArmId, ArmSlot] = slots
        self.active_id: ArmId = active_id
        self.state = state
        self.storage = storage
        self.hub = hub
        self.runner = runner
        self.camera = camera
        self._lock = asyncio.Lock()

    @property
    def active(self) -> ArmSlot:
        return self.slots[self.active_id]

    @property
    def switchable(self) -> bool:
        return len(self.slots) > 1

    def info(self) -> dict[str, Any]:
        return {
            "active": self.active_id,
            "switchable": self.switchable,
            "arms": [
                {
                    "id": slot.id,
                    "label": slot.label,
                    "sim_link": slot.sim_link,
                    "board_link": slot.board_link,
                }
                for slot in self.slots.values()
            ],
        }

    async def switch(self, arm_id: str) -> ArmSlot:
        if arm_id not in self.slots:
            raise KeyError(arm_id)
        async with self._lock:
            if arm_id == self.active_id:
                return self.active
            if self.state.run is not None or self.runner._starting:
                raise ArmBusyError("Cannot switch arms while a task is running; press STOP first.")

            # Stop any background board task on the outgoing arm before switching.
            self.runner._cancel_board()

            slot = self.slots[arm_id]  # type: ignore[index]
            self.active_id = slot.id

            # Rebind runner and camera proxy to the incoming arm's ports and definitions.
            self.runner.sim = slot.sim
            self.runner.board = slot.board
            if hasattr(slot.board, "on_timing"):
                slot.board.on_timing = self.runner._on_board_timing
            self.runner.protocol = slot.protocol
            self.runner.profiles = slot.profiles
            self.runner._fail_since = None
            self.runner._warned_bad_state = False
            self.runner._stop_op = None
            self.camera.set_sim(slot.sim)

            # Reset live telemetry/connection state so the previous arm never bleeds through.
            st = self.state
            st.sim_ok = None
            st.sim = None
            st.last_sample_mono = None
            st.board_connected = None
            st.board_ever_connected = False
            st.awaiting_ready = False
            st.robot_error = None
            st.driver = slot.driver
            st.last_task = next(
                (t for t in self.runner.recent if t.profileId in slot.profiles), None
            )
            self.hub.pipeline_steps = {}

            # Ensure incoming arm's profiles and trials exist in SQLite.
            profiles = list(slot.profiles.values())
            await self.storage.sync_profiles(profiles)
            await self.storage.schedule_trials(slot.protocol, profiles)

            # Broadcast switch before polling so connected UIs reset buffers immediately.
            ts = now_ms()
            self.hub.broadcast(ArmChangedOut(ts=ts, arm=slot.id).wire())
            self.hub.broadcast(PipelineOut(ts=ts, steps={}).wire())
            self.hub.broadcast_status()

            # Trigger an immediate poll so the new arm's live pose & status appear right away.
            try:
                await self.runner.poll_once()
            except Exception:  # noqa: BLE001
                log.exception("initial poll after switching to arm=%s failed", slot.id)

            log.info("Switched active arm to %s (sim=%s board=%s)", slot.id, slot.sim_link, slot.board_link)
            return slot

    async def aclose_all(self) -> None:
        seen: set[int] = set()
        for slot in self.slots.values():
            for obj in (slot.board, slot.sim):
                if id(obj) in seen:
                    continue
                seen.add(id(obj))
                close = getattr(obj, "aclose", None)
                if close is not None:
                    await close()
