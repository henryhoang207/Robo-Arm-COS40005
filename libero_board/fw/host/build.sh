#!/usr/bin/env bash
# Biên dịch lõi firmware trên laptop (WSL): chạy test C++ và tạo thư viện cho "MCU giả".
set -e
cd "$(dirname "$0")"
mkdir -p build
FLAGS="-std=c++17 -O2 -Wall -Wextra -Werror -fno-exceptions -fno-rtti"
g++ $FLAGS ../sketch/franka_mcu.cpp test_franka_mcu.cpp -o build/test_franka_mcu
g++ $FLAGS -shared -fPIC ../sketch/franka_mcu.cpp c_api.cpp -o build/libfranka_mcu.so
./build/test_franka_mcu
