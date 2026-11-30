#!/usr/bin/env bash
# Chạy runner X-VLA (đứng thay board) qua server trên vài task của các bộ bài; server phải đang chạy.
#   bash scripts_eval_suites.sh              # đường direct
#   bash scripts_eval_suites.sh --path mcu   # qua firmware STM32 (MCU giả)
cd "$(dirname "$0")"
export HF_HUB_OFFLINE=1
EXTRA=("$@")
for st in "libero_object 0" "libero_spatial 0" "libero_goal 1" "libero_10 0"; do
  read -r suite task <<< "$st"
  echo "=== $suite task $task ${EXTRA[*]}"
  timeout 900 bash run_wsl.sh runner --policy xvla --suite "$suite" --task-id "$task" --cycles 30 "${EXTRA[@]}" 2>&1 \
    | grep -E '^\[runner\] (MCU|RESET|cycle|chunk|END|ERROR|gateway)' | sed -n '1p;2p;$p;/REJECTED/p;/gateway/p;/ERROR/p'
done
