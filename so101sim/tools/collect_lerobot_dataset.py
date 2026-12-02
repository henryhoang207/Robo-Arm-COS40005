#!/usr/bin/env python3
"""Collect verified-SUCCESS SO-101 pick-and-place episodes into a LeRobot dataset.

Uses `so101sim/board_server`'s exact MuJoCo model, contact-based IK reference controller,
and `TaskEvaluator` ground-truth success detector, recording native MuJoCo radians at 30 Hz
with randomized ball positions and mild start-pose jitter.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import mujoco
import numpy as np

BOARD_SERVER_DIR = Path(__file__).resolve().parents[1] / "board_server"
if str(BOARD_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(BOARD_SERVER_DIR))

from engine import Simulation  # noqa: E402
from protocol import JOINT_NAMES, SCHEMA_VERSION  # noqa: E402
from reference import build_plan  # noqa: E402
from task import BALLS  # noqa: E402

TASK_TEXT: dict[str, str] = {
    "red_ball": "pick the red cube and put it in the box",
    "green_ball": "pick the green cube and put it in the box",
    "blue_ball": "pick the blue cube and put it in the box",
    "yellow_ball": "pick the yellow cube and put it in the box",
}


def _apply_randomization(
    sim: Simulation,
    target: str,
    rng: np.random.Generator,
    jitter_m: float,
    start_jitter_rad: float,
    min_sep_m: float = 0.056,
) -> bool:
    """Jitter all 4 balls within reachable bounds & mild start pose; return True if IK succeeds."""
    nominal: dict[str, np.ndarray] = {}
    q_addrs: dict[str, int] = {}
    for name in BALLS:
        jid = sim.mj.mj_name2id(sim.model, sim.mj.mjtObj.mjOBJ_JOINT, name + "_free")
        addr = int(sim.model.jnt_qposadr[jid])
        q_addrs[name] = addr
        nominal[name] = sim.data.qpos[addr : addr + 2].copy()

    box_xy = sim.data.xpos[sim.task.box, :2].copy()
    shoulder_xy = np.array([-0.039, 0.0])

    # Sample well-separated ball XY positions inside the validated IK reach envelope.
    for _attempt in range(60):
        placed: dict[str, np.ndarray] = {}
        ok = True
        for name in BALLS:
            xy = nominal[name] + rng.uniform(-jitter_m, jitter_m, size=2)
            # Keep inside desk & comfortably inside SO-101 vertical grasp reach (0.12..0.240 m)
            r = float(np.linalg.norm(xy - shoulder_xy))
            if not (0.125 <= r <= 0.238):
                ok = False
                break
            # Keep clear of drop_box outer wall (half-width 0.06 m + ball radius 0.016 m + margin)
            if abs(xy[0] - box_xy[0]) < 0.095 and abs(xy[1] - box_xy[1]) < 0.095:
                ok = False
                break
            if any(float(np.linalg.norm(xy - other)) < min_sep_m for other in placed.values()):
                ok = False
                break
            placed[name] = xy
        if not ok:
            continue

        for name, xy in placed.items():
            sim.data.qpos[q_addrs[name] : q_addrs[name] + 2] = xy

        # Mild start-pose jitter on joints 0..4 (keep gripper open at ready pose)
        if start_jitter_rad > 0.0:
            for i in range(5):
                lo, hi = sim.limits[i]
                q0 = float(sim.data.qpos[sim.qids[i]]) + float(rng.uniform(-start_jitter_rad, start_jitter_rad))
                q0 = float(np.clip(q0, lo + 0.02, hi - 0.02))
                sim.data.qpos[sim.qids[i]] = q0
                sim.data.ctrl[sim.aids[i]] = q0

        sim.mj.mj_forward(sim.model, sim.data)
        try:
            build_plan(sim)
            return True
        except Exception:
            # Restore nominal before retrying
            for name in BALLS:
                sim.data.qpos[q_addrs[name] : q_addrs[name] + 2] = nominal[name]
    return False


def collect_one_episode(
    sim: Simulation,
    renderer: mujoco.Renderer,
    target: str,
    seed: int,
    fps: int,
    jitter_m: float,
    start_jitter_rad: float,
    post_success_frames: int = 10,
) -> tuple[bool, list[dict], dict]:
    """Run one IK reference episode and capture paired RGB + state + action frames at `fps`."""
    sim.command({
        "type": "RESET",
        "schema_version": SCHEMA_VERSION,
        "run_id": sim.run_id,
        "session_id": sim.session_id,
        "target": target,
        "seed": seed,
        "randomize": False,
    })
    rng = np.random.default_rng(seed)
    if jitter_m > 0.0 or start_jitter_rad > 0.0:
        if not _apply_randomization(sim, target, rng, jitter_m, start_jitter_rad):
            return False, [], {"status": "SKIP_IK", "seed": seed, "target": target}

    try:
        sim.start_reference({
            "schema_version": SCHEMA_VERSION,
            "run_id": sim.run_id,
            "session_id": sim.session_id,
        })
    except Exception as exc:
        return False, [], {"status": "ERR_REF", "error": str(exc), "seed": seed, "target": target}

    dt = float(sim.model.opt.timestep)
    frame_period = 1.0 / float(fps)
    next_capture_t = 0.0
    max_steps = int(28.0 / dt)

    raw_obs: list[dict] = []
    ctrls: list[np.ndarray] = []
    extra_left: int | None = None

    def capture() -> None:
        renderer.update_scene(sim.data, camera="overhead_camera")
        overhead = renderer.render().copy()
        renderer.update_scene(sim.data, camera="wrist_camera")
        wrist = renderer.render().copy()
        state = np.array(sim.data.qpos[sim.qids], dtype=np.float32)
        ctrl = np.array(sim.data.ctrl[sim.aids], dtype=np.float32)
        raw_obs.append({
            "overhead": overhead,
            "wrist": wrist,
            "state": state,
        })
        ctrls.append(ctrl)

    # Capture frame 0 before stepping
    capture()
    next_capture_t = frame_period

    for _ in range(max_steps):
        sim.step()
        if float(sim.data.time) + 1e-9 >= next_capture_t:
            capture()
            next_capture_t += frame_period
            if extra_left is not None:
                extra_left -= 1
                if extra_left <= 0:
                    break
        if sim.hold_latched:
            break
        if sim.task.status == "FAILURE":
            break
        if extra_left is None and sim.task.status == "SUCCESS":
            extra_left = post_success_frames
            if extra_left <= 0:
                break

    if sim.task.status != "SUCCESS" or len(raw_obs) < 30:
        return False, [], {
            "status": sim.task.status,
            "reason": sim.task.reason,
            "fault": sim.fault,
            "seed": seed,
            "target": target,
            "frames": len(raw_obs),
        }

    # Shift action by 1 step so action[t] commands the target for t + 1/fps (zero 1-frame lag).
    task_str = TASK_TEXT[target]
    frames: list[dict] = []
    n = len(raw_obs)
    for i in range(n):
        act = ctrls[i + 1] if i + 1 < n else ctrls[-1]
        frames.append({
            "observation.images.overhead": raw_obs[i]["overhead"],
            "observation.images.wrist": raw_obs[i]["wrist"],
            "observation.state": raw_obs[i]["state"],
            "action": act,
            "task": task_str,
        })

    meta = {
        "status": "SUCCESS",
        "seed": seed,
        "target": target,
        "frames": n,
        "sim_time_s": round(float(sim.data.time), 3),
    }
    return True, frames, meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True, help="Output LeRobot dataset directory")
    parser.add_argument("--repo-id", default="local/so101_libero_4cube")
    parser.add_argument("--episodes-per-color", type=int, default=75)
    parser.add_argument("--colors", default=",".join(BALLS))
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--jitter-m", type=float, default=0.020)
    parser.add_argument("--start-jitter-rad", type=float, default=0.03)
    parser.add_argument("--seed-base", type=int, default=1000)
    parser.add_argument("--image-writer-threads", type=int, default=4)
    parser.add_argument("--vcodec", default="h264", help="Video codec (h264 or libsvtav1)")
    parser.add_argument("--crf", type=int, default=24)
    parser.add_argument("--gop", type=int, default=4)
    parser.add_argument("--preset", default="ultrafast")
    parser.add_argument("--streaming-encoding", action="store_true", default=True)
    parser.add_argument("--no-streaming-encoding", action="store_false", dest="streaming_encoding")
    args = parser.parse_args(argv)

    colors = [c.strip() for c in args.colors.split(",") if c.strip()]
    for c in colors:
        if c not in TASK_TEXT:
            parser.error(f"Unknown color: {c}")

    from lerobot.configs.video import RGBEncoderConfig
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    features = {
        "observation.images.overhead": {
            "dtype": "video",
            "shape": (args.height, args.width, 3),
            "names": ["height", "width", "channels"],
        },
        "observation.images.wrist": {
            "dtype": "video",
            "shape": (args.height, args.width, 3),
            "names": ["height", "width", "channels"],
        },
        "observation.state": {
            "dtype": "float32",
            "shape": (6,),
            "names": list(JOINT_NAMES),
        },
        "action": {
            "dtype": "float32",
            "shape": (6,),
            "names": list(JOINT_NAMES),
        },
    }

    if args.out_dir.exists():
        raise SystemExit(f"Refusing to overwrite existing dataset dir: {args.out_dir}")

    rgb_enc = RGBEncoderConfig(
        vcodec=args.vcodec,
        pix_fmt="yuv420p",
        g=args.gop,
        crf=args.crf,
        preset=args.preset if args.vcodec == "h264" else None,
        video_backend="pyav",
    )
    dataset = LeRobotDataset.create(
        repo_id=args.repo_id,
        fps=args.fps,
        features=features,
        root=args.out_dir,
        robot_type="so101_mujoco",
        use_videos=True,
        image_writer_threads=0 if args.streaming_encoding else args.image_writer_threads,
        batch_encoding_size=1,
        streaming_encoding=args.streaming_encoding,
        encoder_threads=4,
        rgb_encoder=rgb_enc,
    )

    sim = Simulation("local", log_dir=None)
    renderer = mujoco.Renderer(sim.model, height=args.height, width=args.width)
    t_start = time.perf_counter()
    kept_total = 0
    attempts_total = 0
    per_color: dict[str, int] = {c: 0 for c in colors}
    manifest: list[dict] = []

    try:
        # Interleave colors so train/val episode slices stay balanced across all 4 tasks.
        seed_cursor = args.seed_base
        target_total = args.episodes_per_color * len(colors)
        while kept_total < target_total:
            for color in colors:
                if per_color[color] >= args.episodes_per_color:
                    continue
                while True:
                    seed = seed_cursor
                    seed_cursor += 1
                    attempts_total += 1
                    # First 20% of episodes use tighter ±8 mm jitter (exact default protocol);
                    # remaining 80% use full ±jitter_m for broader generalization.
                    jitter = 0.008 if per_color[color] < max(1, args.episodes_per_color // 5) else args.jitter_m
                    ok, frames, meta = collect_one_episode(
                        sim, renderer, color, seed, args.fps, jitter, args.start_jitter_rad
                    )
                    if not ok:
                        if attempts_total % 20 == 0:
                            print(f"  [skip] {meta}", flush=True)
                        continue
                    for frame in frames:
                        dataset.add_frame(frame)
                    dataset.save_episode()
                    per_color[color] += 1
                    kept_total += 1
                    meta["episode_index"] = kept_total - 1
                    meta["jitter_m"] = jitter
                    manifest.append(meta)
                    elapsed = time.perf_counter() - t_start
                    rate = kept_total / max(elapsed, 1e-3)
                    eta_s = (target_total - kept_total) / max(rate, 1e-6)
                    if kept_total <= 4 or kept_total % 10 == 0 or kept_total == target_total:
                        print(
                            f"[{kept_total:3d}/{target_total}] {color:11s} seed={seed} "
                            f"frames={meta['frames']} ({elapsed:.1f}s elapsed, ETA {eta_s/60:.1f} min, "
                            f"accept={kept_total}/{attempts_total})",
                            flush=True,
                        )
                    break
        if hasattr(dataset, "finalize"):
            dataset.finalize()
    finally:
        renderer.close()
        sim.close()

    total_s = time.perf_counter() - t_start
    summary = {
        "repo_id": args.repo_id,
        "out_dir": str(args.out_dir),
        "fps": args.fps,
        "image_hw": [args.height, args.width],
        "episodes_kept": kept_total,
        "attempts": attempts_total,
        "per_color": per_color,
        "wall_s": round(total_s, 2),
        "episodes": manifest,
    }
    (args.out_dir / "collection_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    print(f"DONE: {kept_total} episodes ({attempts_total} attempts) in {total_s/60:.2f} min", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
