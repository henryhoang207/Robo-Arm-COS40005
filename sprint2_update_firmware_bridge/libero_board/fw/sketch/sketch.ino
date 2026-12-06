// App Lab sketch for the STM32H5F5 on the VENTUNO Q — franka_ee_v1 command supervisor (Phase 2).
// All logic is in franka_mcu.{h,cpp}; this file only connects Bridge/RPC and the time base.
// Runs on the board inside the vla-npu-dual app since 3 Dec 2026.
#include <Arduino_RouterBridge.h>
#include <zephyr/kernel.h>
#include <vector>

#include "franka_mcu.h"

franka::FrankaMcu mcu;
K_MUTEX_DEFINE(mcu_mutex);

// RPC "franka_mcu_v1": int32 array in, int32 array out. Short callback, only number handling under the mutex;
// no Bridge/Serial/Monitor calls inside (lesson from the 5 Nov prototype).
std::vector<int32_t> exchange(std::vector<int32_t> request) {
  int32_t response[franka::MAX_RESPONSE];
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  const size_t n = mcu.dispatch(request.data(), request.size(), response, k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  return std::vector<int32_t>(response, response + n);
}

void setup() {
  if (!Bridge.begin() || !Bridge.provide("franka_mcu_v1", exchange)) {
    while (true) delay(100);   // registration failed: never emit a command
  }
}

void loop() {
  // The 20 Hz pace comes from k_uptime in tick(); calling it every 2 ms keeps the emit error <= 2 ms.
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  mcu.tick(k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  k_msleep(2);
}
