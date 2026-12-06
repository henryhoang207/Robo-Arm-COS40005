#!/usr/bin/env bash
# Trong WSL: bash measure_so101.sh <file .jsonl>   (không cần tắt web)
R=/mnt/d/so101proja/Robo-Arm-COS40005; V=$HOME/.venvs; H=$(cd "$(dirname "$0")" && pwd); OUT=$(realpath -m "$1")
export PYTHONDONTWRITEBYTECODE=1 MUJOCO_GL=egl GALLIUM_DRIVER=d3d12
(cd $R/so101sim/board_server && exec $V/so101sim/bin/python app.py --mode local --web-port 9000 --tcp-port 9050 --no-viewer --camera-fps 2 --no-logs) > /tmp/so101_9000.log 2>&1 &
P=$!; trap "kill $P" EXIT
for i in $(seq 60); do curl -s localhost:9000/api/observation | grep -q images && break; sleep 1; done
PYTHONPATH=$R/robo-arm-app-main/backend:$V/robo-be/lib/python3.12/site-packages "$HOME/libero/bin/python" "$H/measure_so101.py" "$OUT"
