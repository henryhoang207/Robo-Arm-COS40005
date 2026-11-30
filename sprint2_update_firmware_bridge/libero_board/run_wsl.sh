#!/usr/bin/env bash
# Chạy server/runner trong venv ~/libero với đúng biến môi trường render GPU của WSL.
#   bash run_wsl.sh server [tuỳ chọn server.py]
#   bash run_wsl.sh runner [tuỳ chọn runner.py]
#   bash run_wsl.sh test
set -e
cd "$(dirname "$0")"
source ~/libero/bin/activate
export MUJOCO_GL=egl PYOPENGL_PLATFORM=egl MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA GALLIUM_DRIVER=d3d12
export TOKENIZERS_PARALLELISM=false
what="${1:-}"; shift || true
case "$what" in
  server) echo N | python server.py "$@" ;;
  runner) python runner.py "$@" ;;
  test)   bash fw/host/build.sh && python -m unittest discover -s tests -v ;;
  *) echo "usage: bash run_wsl.sh server|runner|test [args]"; exit 2 ;;
esac
