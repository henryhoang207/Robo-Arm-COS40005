// franka_mcu — STM32H5F5 firmware core for the franka_ee_v1 contract (Phase 2).
//
// Plain C++17, no dynamic allocation, no Arduino/Zephyr dependency. The same file is
//   - compiled into the App Lab sketch (sketch.ino adds Bridge/RPC + timer), and
//   - compiled on the laptop (fw/host) for tests and as the "fake MCU" for the simulation.
//
// Role: receive chunks from the IQ8 in small parts, check them all-or-nothing, queue up to 2 chunks,
// keep the 20 Hz pace and put each due point in the outbox, from which the IQ8 PULLs it for the simulation.
// No contact with the IQ8 for > 2 s, or the IQ8 not emptying the outbox in time -> HOLD (no more points).
//
// Integer units on the wire: position in micrometres (µm), angle in microradians (µrad), gripper in thousandths (-1000..1000).
// No motor output: this is a command supervisor for a simulation.
#pragma once
#include <cstddef>
#include <cstdint>

namespace franka {

constexpr int32_t PROTOCOL_VERSION = 1;          // first element of every request/response
constexpr int32_t FIRMWARE_VERSION = 10100;      // 1.1.0
constexpr int ACTION_DIM = 7;                     // x y z rx ry rz gripper
constexpr int MAX_POINTS = 64;                    // max points per chunk
constexpr int QUEUE_CAPACITY = 2;                 // playing chunk + waiting chunk (double buffer)
constexpr int MAX_POINTS_PER_PART = 4;            // keeps each Bridge message < ~200 bytes of MessagePack
constexpr int OUTBOX_CAPACITY = 6;                // due points not yet pulled by the IQ8 (0.3 s)
constexpr uint32_t PERIOD_MS = 50;                // 20 Hz
constexpr uint32_t HEARTBEAT_TIMEOUT_MS = 2000;
constexpr size_t MAX_REQUEST = 6 + MAX_POINTS_PER_PART * ACTION_DIM;  // 34 numbers
constexpr size_t MAX_RESPONSE = 24;

// Limits — MUST match contract.DEFAULT_LIMITS (a Python test compares them through mcu_get_limits()).
struct Limits {
  int32_t workspace_min_um[3] = {50000, -600000, -150000};   // robot base frame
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
  OP_OPEN = 1,       // [v,1,epoch, base(3 µm), pose(6)]          new session, READY
  OP_HEARTBEAT = 2,  // [v,2,epoch]
  OP_BEGIN = 3,      // [v,3,epoch, seq, obs_id, n_points, crc32]
  OP_PART = 4,       // [v,4,epoch, seq, offset, count, count*7 numbers]
  OP_COMMIT = 5,     // [v,5,epoch, seq]                          check the whole chunk, then queue it
  OP_PULL = 6,       // [v,6,epoch]                               -> + has, seq, index, last, mcu_ms, 7 numbers
  OP_FEEDBACK = 7,   // [v,7,epoch, pose(6)]                      pose measured in the simulation
  OP_ABORT = 8,      // [v,8,epoch]                               -> HOLD
  OP_RESUME = 9,     // [v,9,epoch]                               HOLD -> READY (empty queue)
};

// Return codes: same numbers as contract.REJECT_CODES, so the logs on both sides can be compared.
enum Code : int32_t {
  OK = 0,
  BAD_MESSAGE = 1,
  BAD_CONTRACT = 2,        // wrong PROTOCOL_VERSION
  STALE_RUN = 3,           // wrong epoch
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

// Common response header: [v, code, state, epoch, hold_reason, accepted_seq, completed_seq, pending, outbox]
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

  // Handles one RPC request. Returns the number of elements written to resp (>= RESPONSE_HEADER, <= MAX_RESPONSE).
  size_t dispatch(const int32_t* req, size_t n, int32_t* resp, uint32_t now_ms);

  // Call often (every 1–5 ms) from loop()/timer: watchdog + moves due points to the outbox.
  void tick(uint32_t now_ms);

  State state() const { return state_; }
  HoldReason hold_reason() const { return hold_reason_; }
  const Limits& limits() const { return lim_; }
  uint32_t emitted_total() const { return emitted_total_; }
  uint32_t rejected_total() const { return rejected_total_; }

  static uint32_t crc32(const Point* pts, int n);   // IEEE 802.3, little-endian int32 — same as zlib.crc32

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

  // chunk being assembled
  Chunk asm_;
  int32_t asm_obs_ = 0;
  int32_t asm_expected_ = 0;
  uint32_t asm_crc_ = 0;
  bool asm_active_ = false;

  // ring queue of 2 chunks
  Chunk queue_[QUEUE_CAPACITY];
  int q_head_ = 0, q_len_ = 0;
  int index_ = 0;              // next point of the chunk at the head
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

// Angle (rad) between two axis-angle orientations given in µrad. Also correct when the vector flips sign at ±pi.
float rotation_distance(const int32_t* a_urad, const int32_t* b_urad);

}  // namespace franka
