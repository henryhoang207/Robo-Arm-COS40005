// Sketch đo Bridge/RPC trên VENTUNO Q (STM32H5F5). Nạp qua App Lab (app "Libero Bench").
//   bench_echo(vector<int32>)   -> trả nguyên mảng: đo kích thước gói tối đa và độ trễ
//   bench_uptime()              -> [k_uptime_get_32()]: đo lệch đồng hồ IQ8 <-> MCU
//   franka_mcu_v1(vector<int32>)-> firmware thật (franka_mcu.cpp chép vào lúc push): đo nhịp 20 Hz trên phần cứng
// Đo xong thì nạp lại firmware chính (libero_board/fw/sketch).
#include <Arduino_RouterBridge.h>
#include <zephyr/kernel.h>
#include <vector>

#include "franka_mcu.h"

franka::FrankaMcu mcu;
K_MUTEX_DEFINE(mcu_mutex);

std::vector<int32_t> bench_echo(std::vector<int32_t> values) { return values; }

std::vector<int32_t> bench_uptime() { return std::vector<int32_t>{int32_t(k_uptime_get_32())}; }

std::vector<int32_t> franka_exchange(std::vector<int32_t> request) {
  int32_t response[franka::MAX_RESPONSE];
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  const size_t n = mcu.dispatch(request.data(), request.size(), response, k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  return std::vector<int32_t>(response, response + n);
}

void setup() {
  if (!Bridge.begin() || !Bridge.provide("bench_echo", bench_echo) || !Bridge.provide("bench_uptime", bench_uptime) ||
      !Bridge.provide("franka_mcu_v1", franka_exchange)) {
    while (true) delay(100);
  }
}

void loop() {
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  mcu.tick(k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  k_msleep(2);
}
