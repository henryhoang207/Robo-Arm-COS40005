// API C cho Python (ctypes): biến chính lõi firmware thành "MCU giả" chạy trên laptop.
#include "../sketch/franka_mcu.h"

using franka::FrankaMcu;

extern "C" {

void* mcu_new() { return new FrankaMcu(); }

void mcu_free(void* h) { delete static_cast<FrankaMcu*>(h); }

// Trả số phần tử ghi vào resp (resp phải có >= franka::MAX_RESPONSE chỗ).
int mcu_dispatch(void* h, const int32_t* req, int n, int32_t* resp, uint32_t now_ms) {
  return static_cast<int>(static_cast<FrankaMcu*>(h)->dispatch(req, n < 0 ? 0 : size_t(n), resp, now_ms));
}

void mcu_tick(void* h, uint32_t now_ms) { static_cast<FrankaMcu*>(h)->tick(now_ms); }

uint32_t mcu_crc32(const int32_t* pts, int n_points) {
  return FrankaMcu::crc32(reinterpret_cast<const franka::Point*>(pts), n_points);
}

// 13 số: workspace_min(3), workspace_max(3), reach, step_pos, step_rot, first_pos, first_rot, rot_norm, gripper
void mcu_get_limits(int32_t* out) {
  const franka::Limits L;
  int k = 0;
  for (int i = 0; i < 3; ++i) out[k++] = L.workspace_min_um[i];
  for (int i = 0; i < 3; ++i) out[k++] = L.workspace_max_um[i];
  out[k++] = L.max_reach_um;
  out[k++] = L.max_step_pos_um;
  out[k++] = L.max_step_rot_urad;
  out[k++] = L.max_first_pos_um;
  out[k++] = L.max_first_rot_urad;
  out[k++] = L.max_rot_norm_urad;
  out[k++] = L.gripper_abs_max;
}

// Hằng số cấu hình: protocol, firmware, max_points, queue, points/part, outbox, period_ms, heartbeat_ms
void mcu_get_constants(int32_t* out) {
  out[0] = franka::PROTOCOL_VERSION;
  out[1] = franka::FIRMWARE_VERSION;
  out[2] = franka::MAX_POINTS;
  out[3] = franka::QUEUE_CAPACITY;
  out[4] = franka::MAX_POINTS_PER_PART;
  out[5] = franka::OUTBOX_CAPACITY;
  out[6] = int32_t(franka::PERIOD_MS);
  out[7] = int32_t(franka::HEARTBEAT_TIMEOUT_MS);
}

}  // extern "C"
