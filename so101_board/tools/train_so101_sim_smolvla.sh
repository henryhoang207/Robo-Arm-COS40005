#!/usr/bin/env bash
# Fine-tune SmolVLA on the Milestone B 4-color LIBERO-style SO-101 MuJoCo dataset (sol1 RTX 4090).
set -euo pipefail

BASE="${SO101_MSTONE_B_DIR:-/mnt/data8tb/henry/robot-arm-conversion/so101_milestone_b}"
VENV="${SO101_TRAIN_VENV:-/mnt/data8tb/henry/robot-arm-conversion/runs/validation/venvs/libero}"
DATASET_ROOT="${1:-/dev/shm/so101_libero_4cube}"
OUT_DIR="${2:-$BASE/runs/smolvla_4cube_v1}"
REPO_ID="${REPO_ID:-local/so101_libero_4cube}"
STEPS="${STEPS:-15000}"
SAVE_FREQ="${SAVE_FREQ:-5000}"
BATCH_SIZE="${BATCH_SIZE:-16}"
GPU_ID="${GPU_ID:-1}"
LR="${LR:-1e-4}"
WARMUP_STEPS="${WARMUP_STEPS:-500}"
DECAY_STEPS="${DECAY_STEPS:-$STEPS}"

export HF_HOME="$BASE/cache/hf"
export HF_LEROBOT_HOME="$BASE/cache/lerobot"
export TMPDIR="/dev/shm/so101_tmp"
mkdir -p "$TMPDIR" "$BASE/logs"
export CUDA_VISIBLE_DEVICES="$GPU_ID"
export TOKENIZERS_PARALLELISM=false
export ACCELERATE_MIXED_PRECISION=bf16

INIT_CKPT="${INIT_CKPT:-$(ls -d "$HF_HOME"/hub/models--lerobot--smolvla_base/snapshots/* | head -n 1)}"

exec "$VENV/bin/lerobot-train" \
  --policy.path="$INIT_CKPT" \
  --policy.empty_cameras=1 \
  --policy.freeze_vision_encoder=true \
  --policy.train_expert_only=true \
  --policy.train_state_proj=true \
  --policy.optimizer_lr="$LR" \
  --policy.scheduler_warmup_steps="$WARMUP_STEPS" \
  --policy.scheduler_decay_steps="$DECAY_STEPS" \
  --policy.use_amp=false \
  --policy.push_to_hub=false \
  --dataset.repo_id="$REPO_ID" \
  --dataset.root="$DATASET_ROOT" \
  --dataset.video_backend=pyav \
  --rename_map='{"observation.images.overhead":"observation.images.camera1","observation.images.wrist":"observation.images.camera2"}' \
  --batch_size="$BATCH_SIZE" \
  --num_workers=4 \
  --steps="$STEPS" \
  --save_freq="$SAVE_FREQ" \
  --log_freq=200 \
  --output_dir="$OUT_DIR" \
  --wandb.enable=false
