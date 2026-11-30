// franka_mcu — lõi firmware STM32H5F5 cho contract franka_ee_v1 (Phase 2).
//
// C++17 thuần, không cấp phát động, không phụ thuộc Arduino/Zephyr: cùng một file được
//   - biên dịch vào sketch App Lab (sketch.ino bọc Bridge/RPC + timer), và
//   - biên dịch trên laptop (fw/host) để test và làm "MCU giả" cho simulation.
//
// Vai trò: nhận chunk từ IQ8 theo từng gói nhỏ, kiểm tra trọn vẹn (all-or-nothing), xếp hàng đợi 2 chunk,
// tự giữ nhịp 20 Hz và đặt từng điểm đến hạn vào hộp thư (outbox) để IQ8 kéo ra (PULL) chuyển tới simulation.
// Mất liên lạc với IQ8 > 2 s, hoặc IQ8 không kéo kịp hộp thư -> HOLD (ngừng phát điểm).
//
// Đơn vị số nguyên trên dây: vị trí micromet (µm), góc microradian (µrad), gripper phần nghìn (-1000..1000).
// Không có đầu ra motor: đây là bộ giám sát lệnh cho simulation.
#pragma once
#include <cstddef>
#include <cstdint>

namespace franka {

constexpr int32_t PROTOCOL_VERSION = 1;          // phần tử đầu của mọi request/response
constexpr int32_t FIRMWARE_VERSION = 10100;      // 1.1.0
constexpr int ACTION_DIM = 7;                     // x y z rx ry rz gripper
constexpr int MAX_POINTS = 64;                    // điểm tối đa mỗi chunk
constexpr int QUEUE_CAPACITY = 2;                 // chunk đang phát + chunk chờ (bộ đệm đôi)
constexpr int MAX_POINTS_PER_PART = 4;            // giữ mỗi gói Bridge < ~200 byte MessagePack
constexpr int OUTBOX_CAPACITY = 6;                // điểm đã đến hạn mà IQ8 chưa kéo (0,3 s)
constexpr uint32_t PERIOD_MS = 50;                // 20 Hz
constexpr uint32_t HEARTBEAT_TIMEOUT_MS = 2000;
constexpr size_t MAX_REQUEST = 6 + MAX_POINTS_PER_PART * ACTION_DIM;  // 34 số
constexpr size_t MAX_RESPONSE = 24;

// Giới hạn — PHẢI khớp contract.DEFAULT_LIMITS (test Python so sánh qua mcu_get_limits()).
struct Limits {
  int32_t workspace_min_um[3] = {50000, -600000, -150000};   // hệ gốc robot
  int32_t workspace_max_um[3] = {900000, 600000, 950000};
  int32_t max_reach_um = 950000;
  int32_t max_step_pos_um = 50000;
  int32_t max_step_rot_urad = 350000;
  int32_t max_first_pos_um = 150000;
  int32_t max_first_rot_urad = 800000;
  int32_t max_rot_norm_urad = 3142593;   // pi + 1e-3
  int32_t gripper_abs_max = 1000;
};

enum Op : int32_t {
  OP_PROBE = 0,      // [v,0,0]                                  -> + fw_version, uptime_ms, emitted, rejected
  OP_OPEN = 1,       // [v,1,epoch, base(3 µm), pose(6)]          phiên mới, READY
  OP_HEARTBEAT = 2,  // [v,2,epoch]
  OP_BEGIN = 3,      // [v,3,epoch, seq, obs_id, n_points, crc32]
  OP_PART = 4,       // [v,4,epoch, seq, offset, count, count*7 số]
  OP_COMMIT = 5,     // [v,5,epoch, seq]                          kiểm tra trọn vẹn rồi xếp hàng
  OP_PULL = 6,       // [v,6,epoch]                               -> + has, seq, index, last, mcu_ms, 7 số
  OP_FEEDBACK = 7,   // [v,7,epoch, pose(6)]                      tư thế đo từ simulation
  OP_ABORT = 8,      // [v,8,epoch]                               -> HOLD
  OP_RESUME = 9,     // [v,9,epoch]                               HOLD -> READY (hàng đợi rỗng)
};

// Mã trả về: trùng số với contract.REJECT_CODES để log hai đầu đối chiếu được.
enum Code : int32_t {
  OK = 0,
  BAD_MESSAGE = 1,
  BAD_CONTRACT = 2,        // sai PROTOCOL_VERSION
  STALE_RUN = 3,           // sai epoch
  STALE_SEQUENCE = 5,
  BAD_LENGTH = 7,
  OUT_OF_WORKSPACE = 9,
  BAD_ROTATION = 10,
  BAD_GRIPPER = 11,
  FIRST_JUMP_TOO_LARGE = 12,
  STEP_TOO_LARGE = 13,
  QUEUE_FULL = 14,
  HOLD_LATCHED = 15,
  CHUNK_INCOMPLETE = 19,
  CRC_MISMATCH = 20,
};

enum State : int32_t { HOLD = 0, READY = 1, EXECUTING = 2 };
enum HoldReason : int32_t { HR_NONE = 0, HR_BOOT = 1, HR_ABORT = 2, HR_HEARTBEAT = 3, HR_OUTBOX_OVERFLOW = 4 };

// Header chung của response: [v, code, state, epoch, hold_reason, accepted_seq, completed_seq, pending, outbox]
constexpr size_t RESPONSE_HEADER = 9;

struct Point { int32_t v[ACTION_DIM]; };

struct Chunk {
  int32_t seq = -1;
  int32_t n = 0;
  Point pts[MAX_POINTS];
};

struct Setpoint {
  int32_t seq, index, last;
  uint32_t mcu_ms;
  Point p;
};

class FrankaMcu {
 public:
  explicit FrankaMcu(const Limits& limits = Limits()) : lim_(limits) {}

  // Xử lý một request RPC. Trả số phần tử đã ghi vào resp (>= RESPONSE_HEADER, <= MAX_RESPONSE).
  size_t dispatch(const int32_t* req, size_t n, int32_t* resp, uint32_t now_ms);

  // Gọi thường xuyên (mỗi 1–5 ms) từ loop()/timer: watchdog + phát điểm đến hạn vào outbox.
  void tick(uint32_t now_ms);

  State state() const { return state_; }
  HoldReason hold_reason() const { return hold_reason_; }
  const Limits& limits() const { return lim_; }
  uint32_t emitted_total() const { return emitted_total_; }
  uint32_t rejected_total() const { return rejected_total_; }

  static uint32_t crc32(const Point* pts, int n);   // IEEE 802.3, little-endian int32 — giống zlib.crc32

 private:
  Limits lim_;
  State state_ = HOLD;
  HoldReason hold_reason_ = HR_BOOT;
  int32_t epoch_ = 0;
  int32_t base_um_[3] = {0, 0, 0};
  int32_t measured_[6] = {0, 0, 0, 0, 0, 0};
  uint32_t last_contact_ms_ = 0;
  uint32_t boot_ms_ = 0;
  bool booted_ = false;

  // lắp ráp chunk đang nhận
  Chunk asm_;
  int32_t asm_obs_ = 0;
  int32_t asm_expected_ = 0;
  uint32_t asm_crc_ = 0;
  bool asm_active_ = false;

  // hàng đợi vòng 2 chunk
  Chunk queue_[QUEUE_CAPACITY];
  int q_head_ = 0, q_len_ = 0;
  int index_ = 0;              // điểm kế tiếp của chunk đầu hàng
  uint32_t next_emit_ms_ = 0;

  Setpoint outbox_[OUTBOX_CAPACITY];
  int o_head_ = 0, o_len_ = 0;

  int32_t accepted_seq_ = -1;
  int32_t completed_seq_ = -1;
  uint32_t emitted_total_ = 0;
  uint32_t rejected_total_ = 0;

  void enter_hold(HoldReason why);
  void clear_motion();
  size_t header(int32_t* resp, Code code) const;
  Code validate(const Chunk& c) const;
  void start_pose(int32_t out[6]) const;
  bool in_workspace(const int32_t* p) const;
};

// Góc (rad) giữa hai hướng axis-angle cho bằng µrad. Đúng cả khi vector đổi dấu ở ±pi.
float rotation_distance(const int32_t* a_urad, const int32_t* b_urad);

}  // namespace franka
