#!/usr/bin/env bash
# Đưa phần firmware + nối STM32 vào app vla-npu-dual trên VENTUNO Q. Chạy bằng Git Bash, board cắm USB-C.
#   bash vla_app/push.sh            chép, biên dịch thử firmware (không nạp), đưa vào app, kiểm tra SHA-256
#   bash vla_app/push.sh rollback   gỡ phần này, trả main.py gốc
# Không khởi động lại app; firmware được nạp ở lần khởi động app kế tiếp.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ADB=$(ls /c/Users/"$USERNAME"/AppData/Local/AppLab/*/data/packages/arduino/tools/adb/*/adb.exe | tail -1)
sh_() { "$ADB" -d shell "$1" | tr -d '\r'; }
APP=/home/arduino/ArduinoApps/vla-npu-dual
ST=/home/arduino/iot_stage
ORIG=0f4d554b65aff01c4867a12a9cede2d9279740afe79c520b01e50fb083539d0a      # main.py của nhóm AI
NEW=$(sha256sum vla_app/main.py | cut -c1-64)
[ "$("$ADB" -d get-state | tr -d '\r')" = device ] || { echo "Board chưa kết nối"; exit 1; }
now=$(sh_ "sha256sum $APP/python/main.py" | cut -c1-64)

if [ "${1:-}" = rollback ]; then
  [ "$now" = "$NEW" ] || [ "$now" = "$ORIG" ] || { echo "main.py trên board đã bị người khác sửa ($now): dừng"; exit 1; }
  sh_ "test \"\$(sha256sum $APP/.iot_backup_main.py | cut -c1-64)\" = $ORIG && cat $APP/.iot_backup_main.py > $APP/python/main.py && rm -rf $APP/sketch $APP/python/stm32_link && echo ROLLBACK_OK; sha256sum $APP/python/main.py"
  exit
fi

[ "$now" = "$ORIG" ] || [ "$now" = "$NEW" ] || { echo "main.py trên board khác bản đã biết ($now): dừng, không ghi đè"; exit 1; }
L=$(mktemp -d); trap 'rm -rf "$L"' EXIT
mkdir -p "$L/iot_stage/stm32_link" "$L/iot_stage/sketch"
cp fw/sketch/{franka_mcu.cpp,franka_mcu.h,sketch.ino,sketch.yaml} "$L/iot_stage/sketch/"
cp vla_app/stm32_link/{gate.py,config.json,README.md} mcu_link.py contract.py "$L/iot_stage/stm32_link/"
cp vla_app/main.py "$L/iot_stage/main.py"
(cd "$L/iot_stage" && find . -type f | sort | xargs sha256sum | sed 's/ \*/  /') > "$L/want"
sh_ "rm -rf $ST"
"$ADB" -d push "$(cygpath -w "$L/iot_stage")" /home/arduino/ | tail -1
sh_ "cd $ST && find . -type f | sort | xargs sha256sum" > "$L/got"
diff "$L/want" "$L/got" && echo "STAGE_OK $(wc -l < "$L/want") file"

echo "Biên dịch thử firmware trên board (không nạp)..."
sh_ "mkdir $ST/build && cp -r $ST/sketch $ST/build/sketch && cd $ST/build/sketch && arduino-cli compile --profile default --fqbn arduino:zephyr:ventunoq:wait_linux_boot=app . > $ST/compile.log 2>&1; echo EXIT \$?; tail -8 $ST/compile.log" | tee "$L/compile"
grep -q '^EXIT 0' "$L/compile" || { echo "Biên dịch lỗi: CHƯA đưa gì vào app"; exit 1; }

sh_ "set -e; cd $APP; test -f .iot_backup_main.py || cp -p python/main.py .iot_backup_main.py
rm -rf sketch python/stm32_link; cp -r $ST/sketch sketch; cp -r $ST/stm32_link python/stm32_link
python3 -m py_compile python/stm32_link/gate.py; rm -rf python/stm32_link/__pycache__
cat $ST/main.py > python/main.py"
sh_ "cd $APP && sha256sum sketch/* python/stm32_link/* python/main.py | sed 's# sketch/# ./sketch/#; s# python/stm32_link/# ./stm32_link/#; s# python/main.py# ./main.py#' | sort -k2" > "$L/app"
diff <(sort -k2 "$L/want") "$L/app" && echo "APP_OK: $(wc -l < "$L/app") file trong app khớp SHA-256 với laptop"
sh_ "rm -rf $ST"
