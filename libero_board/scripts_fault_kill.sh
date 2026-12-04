#!/usr/bin/env bash
# Test lỗi: giết runner khi chunk đang chạy (giống rút cáp). Server phải HOLD, ABORTED, không bước thêm.
cd "$(dirname "$0")"
bash run_wsl.sh runner --policy wiggle --cycles 20 > /tmp/lb_fault_runner.log 2>&1 &
sleep 4.7
pkill -9 -f "[r]unner.py --policy wiggle"
sleep 3
s1=$(curl -s http://127.0.0.1:8000/api/state)
sleep 2
s2=$(curl -s http://127.0.0.1:8000/api/state)
python3 - "$s1" "$s2" <<'PY'
import json, sys
a, b = json.loads(sys.argv[1]), json.loads(sys.argv[2])
print({k: a[k] for k in ('status', 'end_reason', 'hold_latched', 'hold_reason', 'step', 'completed_sequence', 'accepted_sequence')})
print('step frozen after 2 s:', a['step'] == b['step'], '| mid-chunk:', a['step'] % 30 != 0)
PY
grep -E "cycle|RESET" /tmp/lb_fault_runner.log
