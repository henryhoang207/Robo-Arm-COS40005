#!/usr/bin/env python3
"""Closed-loop MuJoCo evaluation of a PyTorch SmolVLA checkpoint in `so101sim`.

Mirrors `BoardLink` (`SO101_BOARD_CHUNK_K=25` at 30 Hz, speed/limit clamping, native radians)
on unseen validation seeds across all 4 ball colors, and optionally dumps a real closed-loop
calibration sample bundle (`.npz`) for W8A16 QDQ quantization.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import mujoco
import numpy as np
import torch

BOARD_SERVER_DIR = Path(__file__).resolve().parents[1] / "board_server"
if str(BOARD_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(BOARD_SERVER_DIR))

from engine import Simulation  # noqa: E402
from protocol import SCHEMA_VERSION  # noqa: E402
from task import BALLS  # noqa: E402

TASK_TEXT: dict[str, str] = {
    "red_ball": "pick the red cube and put it in the box",
    "green_ball": "pick the green cube and put it in the box",
    "blue_ball": "pick the blue cube and put it in the box",
    "yellow_ball": "pick the yellow cube and put it in the box",
}

SPEED_RAD_S = (2.0, 2.0, 2.0, 3.0, 3.0, 4.0)
SPEED_MARGIN = 0.9


def build_chunk_points(
    actions_rad: np.ndarray,
    measured: np.ndarray,
    limits: list[tuple[float, float]],
    fps: float = 30.0,
) -> tuple[list[dict], float]:
    points: list[dict] = []
    prev = measured.astype(float).copy()
    elapsed = 0.0
    for row in actions_rad:
        target = [
            float(np.clip(float(v), lo + 1e-6, hi - 1e-6))
            for v, (lo, hi) in zip(row, limits)
        ]
        step = max(
            1.0 / fps,
            max(abs(a - b) / (SPEED_MARGIN * spd) for a, b, spd in zip(target, prev, SPEED_RAD_S)),
        )
        elapsed += math.ceil(step * 1000.0) / 1000.0
        if elapsed > 10.0 and points:
            break
        points.append({"time_from_start": round(elapsed, 3), "joint_targets": target})
        prev = np.asarray(target, dtype=float)
    return points, elapsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True, help="Path to pretrained_model dir")
    parser.add_argument("--episodes-per-color", type=int, default=5)
    parser.add_argument("--colors", default=",".join(BALLS))
    parser.add_argument("--chunk-k", type=int, default=25)
    parser.add_argument("--fps", type=float, default=30.0)
    parser.add_argument("--max-sim-s", type=float, default=28.0)
    parser.add_argument("--seed-base", type=int, default=9000)
    parser.add_argument("--jitter-m", type=float, default=0.008)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--dump-calib-npz", type=Path, default=None)
    parser.add_argument("--calib-count", type=int, default=32)
    args = parser.parse_args(argv)

    colors = [c.strip() for c in args.colors.split(",") if c.strip()]

    from lerobot.policies.factory import make_pre_post_processors
    from lerobot.policies.smolvla.modeling_smolvla import SmolVLAPolicy

    t0 = time.perf_counter()
    policy = SmolVLAPolicy.from_pretrained(str(args.checkpoint)).to(args.device)
    policy.eval()
    preprocessor, postprocessor = make_pre_post_processors(
        policy_cfg=policy.config,
        pretrained_path=str(args.checkpoint),
    )
    in_feats = set(policy.config.input_features.keys())
    cam1_key = "observation.images.camera1" if "observation.images.camera1" in in_feats else "observation.images.overhead"
    cam2_key = "observation.images.camera2" if "observation.images.camera2" in in_feats else "observation.images.wrist"
    print(f"Loaded {args.checkpoint} in {time.perf_counter()-t0:.1f}s (keys: {cam1_key}, {cam2_key})", flush=True)

    sim = Simulation("local", log_dir=None)
    renderer = mujoco.Renderer(sim.model, height=480, width=640)
    dt = float(sim.model.opt.timestep)

    results: list[dict] = []
    calib_over: list[np.ndarray] = []
    calib_wrist: list[np.ndarray] = []
    calib_state: list[np.ndarray] = []
    calib_task: list[str] = []

    try:
        for c_idx, color in enumerate(colors):
            ok_c = 0
            for e_idx in range(args.episodes_per_color):
                seed = args.seed_base + c_idx * 100 + e_idx
                sim.command({
                    "type": "RESET",
                    "schema_version": SCHEMA_VERSION,
                    "run_id": sim.run_id,
                    "session_id": sim.session_id,
                    "target": color,
                    "seed": seed,
                    "randomize": args.jitter_m > 0,
                })
                if args.jitter_m > 0.008:
                    rng = np.random.default_rng(seed)
                    for name in BALLS:
                        jid = sim.mj.mj_name2id(sim.model, sim.mj.mjtObj.mjOBJ_JOINT, name + "_free")
                        addr = int(sim.model.jnt_qposadr[jid])
                        sim.data.qpos[addr : addr + 2] += rng.uniform(-(args.jitter_m - 0.008), args.jitter_m - 0.008, 2)
                    sim.mj.mj_forward(sim.model, sim.data)

                task_str = TASK_TEXT[color]
                policy.reset()
                seq = 0
                chunks = 0
                t_ep = time.perf_counter()

                while float(sim.data.time) < args.max_sim_s:
                    if sim.hold_latched or sim.task.status in ("SUCCESS", "FAILURE", "ABORTED"):
                        break
                    renderer.update_scene(sim.data, camera="overhead_camera")
                    overhead = renderer.render().copy()
                    renderer.update_scene(sim.data, camera="wrist_camera")
                    wrist = renderer.render().copy()
                    state = np.array(sim.data.qpos[sim.qids], dtype=np.float32)

                    if args.dump_calib_npz and len(calib_state) < args.calib_count and (chunks % 3 == 0):
                        calib_over.append(overhead)
                        calib_wrist.append(wrist)
                        calib_state.append(state)
                        calib_task.append(task_str)

                    obs_batch = {
                        cam1_key: torch.from_numpy(overhead).permute(2, 0, 1).float().div(255.0).unsqueeze(0),
                        cam2_key: torch.from_numpy(wrist).permute(2, 0, 1).float().div(255.0).unsqueeze(0),
                        "observation.state": torch.from_numpy(state).unsqueeze(0),
                        "task": [task_str],
                    }

                    with torch.inference_mode():
                        batch = preprocessor(obs_batch)
                        torch.manual_seed(seed + chunks)
                        pred = policy.predict_action_chunk(batch)
                        chunk_t = postprocessor(pred)
                    actions = chunk_t[0, : args.chunk_k, :6].detach().cpu().numpy()

                    points, dur = build_chunk_points(actions, state, sim.limits, fps=args.fps)
                    sim.command({
                        "type": "ACTION_CHUNK",
                        "schema_version": SCHEMA_VERSION,
                        "run_id": sim.run_id,
                        "session_id": sim.session_id,
                        "sequence_id": seq,
                        "points": points,
                        "timeout": min(dur + 3.0, 60.0),
                        "valid_for_s": 60.0,
                        "allow_gripper_contact": True,
                    })
                    max_chunk_steps = int((dur + 2.0) / dt)
                    for _ in range(max_chunk_steps):
                        sim.step()
                        if (
                            sim.hold_latched
                            or sim.task.status in ("SUCCESS", "FAILURE", "ABORTED")
                            or sim.last_completed_sequence >= seq
                        ):
                            break
                    seq += 1
                    chunks += 1

                ok = sim.task.status == "SUCCESS"
                if ok:
                    ok_c += 1
                row = {
                    "target": color,
                    "seed": seed,
                    "status": sim.task.status,
                    "reason": sim.task.reason,
                    "grasped": sim.task.grasped,
                    "lifted": sim.task.lifted,
                    "in_box": sim.task.in_box,
                    "max_height_m": round(float(sim.task.max_height), 4),
                    "chunks": chunks,
                    "sim_time_s": round(float(sim.data.time), 2),
                    "wall_s": round(time.perf_counter() - t_ep, 2),
                }
                results.append(row)
                print(
                    f"  {color:11s} seed={seed}: {row['status']:7s} "
                    f"(grasp={row['grasped']} lift={row['lifted']} box={row['in_box']} "
                    f"chunks={chunks} t={row['sim_time_s']:.1f}s)",
                    flush=True,
                )
            print(f"==> {color}: {ok_c}/{args.episodes_per_color} SUCCESS", flush=True)
    finally:
        renderer.close()
        sim.close()

    total_ok = sum(r["status"] == "SUCCESS" for r in results)
    summary = {
        "checkpoint": str(args.checkpoint),
        "chunk_k": args.chunk_k,
        "jitter_m": args.jitter_m,
        "successes": total_ok,
        "total": len(results),
        "success_rate": round(total_ok / max(len(results), 1), 4),
        "per_color": {
            c: {
                "successes": sum(r["status"] == "SUCCESS" and r["target"] == c for r in results),
                "total": sum(r["target"] == c for r in results),
            }
            for c in colors
        },
        "episodes": results,
    }
    print(f"\nOVERALL: {total_ok}/{len(results)} ({100*summary['success_rate']:.1f}%) SUCCESS", flush=True)
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if args.dump_calib_npz and calib_state:
        args.dump_calib_npz.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            args.dump_calib_npz,
            overhead_rgb=np.stack(calib_over, axis=0),
            wrist_rgb=np.stack(calib_wrist, axis=0),
            state_rad=np.stack(calib_state, axis=0),
            task=np.asarray(calib_task),
        )
        print(f"Saved calibration bundle ({len(calib_state)} frames) -> {args.dump_calib_npz}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
