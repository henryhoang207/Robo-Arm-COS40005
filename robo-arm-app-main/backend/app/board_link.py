"""BoardPort to the real VENTUNO Q running `so101_board/smolvla_server.py` (Phase 3 / Milestone A).

`SO101_SIM_LINK=real` + `SO101_BOARD_LINK=real`:
- `so101sim/board_server/app.py --mode local --no-viewer` runs the real SO-101 MuJoCo simulation
  on `:8000` (so the web backend retains direct RESET / ABORT / RESUME control for <20 ms STOP).
- `so101_board/smolvla_server.py` runs persistently on the VENTUNO Q on `:8767` (reached via
  USB-C `adb forward tcp:8767 tcp:8767` at `http://127.0.0.1:8767`, or over LAN at
  `http://<board IP>:8767`).
- On `send_prompt`, `BoardLink` starts a background closed-loop control task that reads paired
  observations (`GET /api/observation`), requests SmolVLA W8A16 action chunks from the board
  (`POST /api/infer`), enforces SO-101 joint/speed limits (`build_chunk`), and queues
  `ACTION_CHUNK`s via `POST /api/action` until the episode finishes or STOP cancels the loop.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any, Callable, Sequence

import httpx

from .ports import BoardError, SimError
from .settings import Settings

log = logging.getLogger("so101.board_link")

# Matches `so101sim/board_server/settings.json` max_target_speed_rad_s and `board_runner.py`.
SPEED_RAD_S = (2.0, 2.0, 2.0, 3.0, 3.0, 4.0)
SPEED_MARGIN = 0.9
DATASET_FPS = 30.0
LIMIT_MARGIN_RAD = 1e-6
MAX_CHUNK_S = 10.0
HEALTH_CACHE_S = 5.0
FALLBACK_LIMITS: tuple[tuple[float, float], ...] = (
    (-1.91986, 1.91986),
    (-1.74533, 1.74533),
    (-1.69, 1.69),
    (-1.65806, 1.65806),
    (-2.74385, 2.84121),
    (-0.17453, 1.74533),
)


def build_chunk(
    actions_rad: Sequence[Sequence[float]],
    measured: Sequence[float],
    limits: Sequence[Sequence[float]],
    speeds: Sequence[float] = SPEED_RAD_S,
    fps: float = DATASET_FPS,
    max_chunk_s: float = MAX_CHUNK_S,
) -> tuple[list[dict[str, Any]], int, float]:
    """Convert raw model joint targets (rad) into speed- and limit-safe ACTION_CHUNK points.

    Clamps every joint into `[lo + eps, hi - eps]` and stretches any step that would exceed
    `SPEED_MARGIN * max_speeds`. If cumulative duration would exceed `max_chunk_s`, truncates
    the chunk cleanly once at least one point fits so the loop can re-observe instead of aborting.
    """
    points: list[dict[str, Any]] = []
    previous = [float(v) for v in measured]
    elapsed = 0.0
    clipped = 0
    for row in actions_rad:
        if len(row) != 6:
            raise ValueError(f"Expected 6 joint targets, got {len(row)}")
        target: list[float] = []
        row_clipped = False
        for v, (lo, hi) in zip(row, limits):
            fv = float(v)
            if not math.isfinite(fv):
                raise ValueError("Model returned non-finite joint target")
            clamped = min(max(fv, float(lo) + LIMIT_MARGIN_RAD), float(hi) - LIMIT_MARGIN_RAD)
            if abs(clamped - fv) > 2 * LIMIT_MARGIN_RAD:
                row_clipped = True
            target.append(clamped)
        step = max(
            1.0 / fps,
            max(abs(a - b) / (SPEED_MARGIN * spd) for a, b, spd in zip(target, previous, speeds)),
        )
        next_elapsed = elapsed + math.ceil(step * 1000.0) / 1000.0
        if next_elapsed > max_chunk_s:
            if points:
                break
            raise ValueError(
                f"First chunk step needs {next_elapsed:.2f} s (> {max_chunk_s:.0f} s)"
            )
        elapsed = next_elapsed
        if row_clipped:
            clipped += 1
        points.append({"time_from_start": round(elapsed, 3), "joint_targets": target})
        previous = target
    if not points:
        raise ValueError("Model returned an empty action chunk")
    return points, clipped, elapsed


def _extract_limits(raw_state: dict[str, Any]) -> tuple[tuple[float, float], ...]:
    raw = raw_state.get("joint_limits")
    if isinstance(raw, list) and len(raw) == 6:
        parsed: list[tuple[float, float]] = []
        for pair in raw:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                lo, hi = float(pair[0]), float(pair[1])
                if math.isfinite(lo) and math.isfinite(hi) and hi > lo:
                    parsed.append((lo, hi))
        if len(parsed) == 6:
            return tuple(parsed)
    return FALLBACK_LIMITS


class BoardLink:
    """Real BoardPort talking to `so101_board/smolvla_server.py` on VENTUNO Q."""

    kind = "real"

    def __init__(
        self,
        settings: Settings,
        sim: Any,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not hasattr(sim, "get_observation") or not hasattr(sim, "send_action_chunk"):
            raise ValueError("SO101_BOARD_LINK=real needs SO101_SIM_LINK=real (SimClient)")
        self.settings = settings
        self.sim = sim
        self._http = client or httpx.AsyncClient(
            base_url=settings.board_url,
            timeout=httpx.Timeout(settings.board_infer_timeout_s, connect=settings.board_timeout_ms / 1000.0),
        )
        self._loop_task: asyncio.Task[None] | None = None
        self._health_task: asyncio.Task[bool] | None = None
        self._reachable: bool | None = None
        self._checked_at: float = 0.0
        self._inferring: bool = False
        self.on_timing: Callable[[dict[str, float]], None] | None = None

    async def aclose(self) -> None:
        self.cancel()
        if self._health_task is not None and not self._health_task.done():
            self._health_task.cancel()
        await self._http.aclose()

    def cancel(self) -> None:
        """Stop the active inference loop immediately (safe to call from sync STOP handler)."""
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            task.cancel()

    # --- board reachability (cached 5 s, non-blocking after initial check) ----

    async def _probe_status(self) -> bool:
        try:
            resp = await self._http.get(
                "/api/status", timeout=self.settings.board_timeout_ms / 1000.0
            )
            ok = resp.status_code == 200 and bool(resp.json().get("ok"))
        except (httpx.HTTPError, ValueError):
            ok = False
        self._reachable = ok
        self._checked_at = time.monotonic()
        return ok

    async def check_now(self) -> bool:
        """Force a fresh `/api/status` probe (used by Reconnect and before starting a run)."""
        if self._health_task is None or self._health_task.done():
            self._health_task = asyncio.create_task(self._probe_status())
        return await asyncio.shield(self._health_task)

    async def is_reachable(self) -> bool:
        """Cached board health so the 10 Hz poll loop never stalls waiting on HTTP."""
        now = time.monotonic()
        if self._reachable is None:
            return await self.check_now()
        if self._inferring and self._reachable:
            # An active /api/infer request is already in flight and will detect any transport
            # failure directly; skip redundant background /api/status probes that could time out
            # behind long NPU/CPU inference chunks.
            return True
        if now - self._checked_at >= HEALTH_CACHE_S and (
            self._health_task is None or self._health_task.done()
        ):
            self._health_task = asyncio.create_task(self._probe_status())
        return self._reachable

    # --- BoardPort -----------------------------------------------------------

    async def send_prompt(
        self, run_id: int, profile_id: str, task_text: str, seed: int
    ) -> None:
        fresh = (
            self._reachable is True and (time.monotonic() - self._checked_at) < HEALTH_CACHE_S
        )
        if not fresh and not await self.check_now():
            raise BoardError(
                f"SmolVLA board server at {self.settings.board_url} is unreachable"
            )
        try:
            sim_state = await self.sim.get_state()
        except SimError as exc:
            raise BoardError(f"Cannot read simulator state before board start: {exc}") from exc
        if not sim_state.sim_run_id:
            raise BoardError("Simulator has no active run_id after RESET")

        self.cancel()
        self._loop_task = asyncio.create_task(
            self._run_loop(run_id, sim_state.sim_run_id, task_text, seed),
            name=f"so101-board-run-{run_id}",
        )

    async def _wait_observation(
        self, sim_run_id: str, min_sim_time: float, timeout_s: float = 15.0
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            obs = await self.sim.get_observation()
            if obs is not None:
                pkt_t = obs.get("sim_time")
                fresh_t = (
                    min_sim_time <= 0.0
                    or (pkt_t is not None and float(pkt_t) >= min_sim_time - 1e-6)
                )
                images = obs.get("images")
                if (
                    not obs.get("stale")
                    and obs.get("run_id") == sim_run_id
                    and fresh_t
                    and isinstance(images, dict)
                    and images.get("overhead")
                    and images.get("wrist")
                    and isinstance(obs.get("joint_positions"), list)
                    and len(obs["joint_positions"]) == 6
                ):
                    return obs
            await asyncio.sleep(0.15)
        return None

    async def _run_loop(
        self, run_id: int, sim_run_id: str, task_text: str, seed: int
    ) -> None:
        min_sim_time = 0.0
        chunk_idx = 0
        try:
            while True:
                state = await self.sim.get_state()
                if (
                    state.hold
                    or state.sim_run_id != sim_run_id
                    or state.episode_status in ("SUCCESS", "FAILURE", "ABORTED")
                ):
                    return

                obs = await self._wait_observation(sim_run_id, min_sim_time)
                if obs is None:
                    log.warning("run %s: timed out waiting for paired camera observation", run_id)
                    return

                payload = {
                    "overhead_jpeg_b64": obs["images"]["overhead"],
                    "wrist_jpeg_b64": obs["images"]["wrist"],
                    "joint_positions_rad": [float(v) for v in obs["joint_positions"]],
                    "task": task_text,
                    "k": self.settings.board_chunk_k,
                    "seed": int(seed) + chunk_idx,
                }
                self._inferring = True
                try:
                    resp = await self._http.post("/api/infer", json=payload)
                except httpx.HTTPError as exc:
                    log.warning("run %s: board /api/infer transport failed: %s", run_id, exc)
                    self._reachable = False
                    self._checked_at = time.monotonic()
                    return
                finally:
                    self._inferring = False
                if resp.status_code != 200:
                    log.warning(
                        "run %s: board /api/infer returned HTTP %s: %s",
                        run_id,
                        resp.status_code,
                        resp.text[:200],
                    )
                    self._reachable = False
                    self._checked_at = time.monotonic()
                    return
                self._reachable = True
                self._checked_at = time.monotonic()
                data = resp.json()
                actions = data.get("actions_rad")
                if not isinstance(actions, list) or not actions:
                    log.warning("run %s: board returned empty actions_rad", run_id)
                    return

                timings = data.get("timings_ms")
                if isinstance(timings, dict) and self.on_timing is not None:
                    self.on_timing(timings)

                # Re-check simulator state after inference: never send a chunk after STOP/reset.
                current = await self.sim.get_state()
                if (
                    current.hold
                    or current.sim_run_id != sim_run_id
                    or current.episode_status in ("SUCCESS", "FAILURE", "ABORTED")
                ):
                    return

                limits = _extract_limits(current.raw)
                points, clipped, duration = build_chunk(actions, current.joint_positions, limits)
                seq = current.accepted_sequence + 1
                log.info(
                    "run %s chunk %d: seq=%d pts=%d dur=%.2fs clipped=%d timings=%s",
                    run_id,
                    chunk_idx + 1,
                    seq,
                    len(points),
                    duration,
                    clipped,
                    timings,
                )
                try:
                    await self.sim.send_action_chunk(
                        seq, points, timeout=min(duration + 3.0, 60.0)
                    )
                except SimError as exc:
                    log.warning("run %s: simulator rejected chunk seq=%d: %s", run_id, seq, exc)
                    return

                # Wait until simulator finishes executing this chunk (or stops/ends).
                wait_deadline = time.monotonic() + duration + 5.0
                while time.monotonic() < wait_deadline:
                    now_state = await self.sim.get_state()
                    completed = int(now_state.raw.get("completed_sequence", -1))
                    if (
                        now_state.hold
                        or now_state.sim_run_id != sim_run_id
                        or now_state.episode_status in ("SUCCESS", "FAILURE", "ABORTED")
                    ):
                        return
                    if completed >= seq:
                        min_sim_time = max(min_sim_time, now_state.sim_time)
                        break
                    await asyncio.sleep(0.1)
                chunk_idx += 1
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("run %s: board inference loop failed", run_id)
