#!/usr/bin/env bash
# Chạy runner IQ8 thật trên vài cấu hình liên tiếp (server simulation phải đang chạy trên laptop).
cd "$(dirname "$0")"
source ~/libero/bin/activate
for spec in "libero_object 0 mcu" "libero_spatial 0 direct"; do
  read -r suite task path <<< "$spec"
  echo "=== $suite $task $path"
  python -u board_runner/deploy_runner.py --suite "$suite" --task-id "$task" --path "$path" 2>&1 \
    | grep -E "\] cycle|RUN_DONE 2026|RUN_FAILED 2026|LỖI|Evidence:|gateway stopped" | grep -v "edeac39\|025351\|025629"
done
