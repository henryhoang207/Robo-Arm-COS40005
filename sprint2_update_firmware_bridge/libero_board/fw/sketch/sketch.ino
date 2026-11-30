// Sketch App Lab cho STM32H5F5 trên VENTUNO Q — giám sát lệnh franka_ee_v1 (Phase 2).
// Toàn bộ logic nằm trong franka_mcu.{h,cpp}; file này chỉ nối Bridge/RPC và nhịp thời gian.
// CHƯA nạp lên board thật (25/11): cần kiểm tra lại kiểu tham số Bridge.provide với RouterBridge đang cài.
#include <Arduino_RouterBridge.h>
#include <zephyr/kernel.h>
#include <vector>

#include "franka_mcu.h"

franka::FrankaMcu mcu;
K_MUTEX_DEFINE(mcu_mutex);

// RPC "franka_mcu_v1": mảng int32 vào, mảng int32 ra. Callback ngắn, chỉ xử lý số dưới mutex;
// không gọi Bridge/Serial/Monitor bên trong (bài học từ prototype 05/11).
std::vector<int32_t> exchange(std::vector<int32_t> request) {
  int32_t response[franka::MAX_RESPONSE];
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  const size_t n = mcu.dispatch(request.data(), request.size(), response, k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  return std::vector<int32_t>(response, response + n);
}

void setup() {
  if (!Bridge.begin() || !Bridge.provide("franka_mcu_v1", exchange)) {
    while (true) delay(100);   // đăng ký thất bại: không bao giờ phát lệnh
  }
}

void loop() {
  // Nhịp 20 Hz được tính theo k_uptime trong tick(); gọi mỗi 2 ms để sai lệch phát điểm <= 2 ms.
  k_mutex_lock(&mcu_mutex, K_FOREVER);
  mcu.tick(k_uptime_get_32());
  k_mutex_unlock(&mcu_mutex);
  k_msleep(2);
}
