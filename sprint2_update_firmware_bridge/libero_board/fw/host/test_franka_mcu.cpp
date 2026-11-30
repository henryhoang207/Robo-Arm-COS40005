// Test lõi firmware trên laptop: g++ -std=c++17 (xem build.sh). Không cần board.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

#include "../sketch/franka_mcu.h"

using namespace franka;

static int failures = 0, checks = 0;
#define CHECK(cond)                                                              \
  do {                                                                           \
    ++checks;                                                                    \
    if (!(cond)) {                                                               \
      ++failures;                                                                \
      std::printf("  FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond);              \
    }                                                                            \
  } while (0)

// Gốc robot và tư thế đầu giống libero_object (đo 23/11), đơn vị µm / µrad.
static const int32_t BASE[3] = {-600000, 0, 0};
static const int32_t START[6] = {-153000, -6000, 248000, 3141000, 0, 0};
static const int32_t EPOCH = 12345;

struct Rig {
  FrankaMcu mcu;
  uint32_t now = 1000;
  int32_t resp[MAX_RESPONSE];
  size_t len = 0;
  int32_t seq = -1;

  int32_t call(std::vector<int32_t> req) {
    len = mcu.dispatch(req.data(), req.size(), resp, now);
    return resp[1];
  }
  int32_t open() {
    std::vector<int32_t> r = {PROTOCOL_VERSION, OP_OPEN, EPOCH, BASE[0], BASE[1], BASE[2]};
    r.insert(r.end(), START, START + 6);
    return call(r);
  }
  // Chunk thẳng đứng: mỗi điểm cao thêm dz µm.
  std::vector<Point> line(int n, int32_t dz, int32_t grip = -1000) {
    std::vector<Point> pts(n);
    for (int i = 0; i < n; ++i) {
      for (int k = 0; k < 6; ++k) pts[i].v[k] = START[k];
      pts[i].v[2] += dz * (i + 1);
      pts[i].v[6] = grip;
    }
    return pts;
  }
  // Gửi đủ BEGIN/PART/COMMIT; trả mã của bước cuối (hoặc bước đầu tiên lỗi).
  int32_t send(const std::vector<Point>& pts, int32_t s = -2, uint32_t crc_override = 0) {
    if (s == -2) s = ++seq;
    const uint32_t crc = crc_override ? crc_override : FrankaMcu::crc32(pts.data(), int(pts.size()));
    int32_t c = call({PROTOCOL_VERSION, OP_BEGIN, EPOCH, s, 7, int32_t(pts.size()), int32_t(crc)});
    if (c != OK) return c;
    for (size_t off = 0; off < pts.size(); off += MAX_POINTS_PER_PART) {
      const int cnt = int(std::min<size_t>(MAX_POINTS_PER_PART, pts.size() - off));
      std::vector<int32_t> r = {PROTOCOL_VERSION, OP_PART, EPOCH, s, int32_t(off), cnt};
      for (int i = 0; i < cnt; ++i) r.insert(r.end(), pts[off + i].v, pts[off + i].v + ACTION_DIM);
      c = call(r);
      if (c != OK) return c;
    }
    return call({PROTOCOL_VERSION, OP_COMMIT, EPOCH, s});
  }
  // Kéo hết outbox; trả số điểm lấy được, ghi điểm cuối vào last.
  int pull_all(int32_t* last_seq = nullptr, int32_t* last_index = nullptr, int32_t* last_flag = nullptr) {
    int got = 0;
    while (true) {
      call({PROTOCOL_VERSION, OP_PULL, EPOCH});
      if (resp[RESPONSE_HEADER] == 0) return got;
      ++got;
      if (last_seq) *last_seq = resp[RESPONSE_HEADER + 1];
      if (last_index) *last_index = resp[RESPONSE_HEADER + 2];
      if (last_flag) *last_flag = resp[RESPONSE_HEADER + 3];
    }
  }
  // Chạy thời gian tiến lên ms, tick mỗi 2 ms, kéo outbox mỗi pull_every ms (0 = không kéo).
  int advance(uint32_t ms, uint32_t pull_every = 10) {
    int got = 0;
    for (uint32_t t = 0; t < ms; t += 2) {
      now += 2;
      mcu.tick(now);
      if (pull_every && (t % pull_every) == 0) got += pull_all();
    }
    return got;
  }
};

static void test_boot_and_open() {
  Rig r;
  CHECK(r.mcu.state() == HOLD && r.mcu.hold_reason() == HR_BOOT);
  CHECK(r.call({PROTOCOL_VERSION, OP_PROBE, 0}) == OK && r.len == RESPONSE_HEADER + 4 && r.resp[RESPONSE_HEADER] == FIRMWARE_VERSION);
  CHECK(r.call({PROTOCOL_VERSION, OP_HEARTBEAT, EPOCH}) == STALE_RUN);   // chưa OPEN
  CHECK(r.call({99, OP_PROBE, 0}) == BAD_CONTRACT);
  CHECK(r.open() == OK && r.mcu.state() == READY);
  CHECK(r.open() == STALE_RUN);                                         // không dùng lại epoch
  CHECK(r.call({PROTOCOL_VERSION, OP_HEARTBEAT, EPOCH + 1}) == STALE_RUN);
}

static void test_chunk_emits_every_point_at_20hz() {
  Rig r;
  r.open();
  CHECK(r.send(r.line(30, 3000)) == OK);
  CHECK(r.mcu.state() == EXECUTING);
  std::vector<uint32_t> times;
  std::vector<int32_t> idx;
  int32_t last_flag = 0;
  for (int t = 0; t < 2000 && r.mcu.state() == EXECUTING; t += 2) {
    r.now += 2;
    r.mcu.tick(r.now);
    while (true) {
      r.call({PROTOCOL_VERSION, OP_PULL, EPOCH});
      if (!r.resp[RESPONSE_HEADER]) break;
      idx.push_back(r.resp[RESPONSE_HEADER + 2]);
      times.push_back(uint32_t(r.resp[RESPONSE_HEADER + 4]));
      last_flag = r.resp[RESPONSE_HEADER + 3];
    }
  }
  CHECK(idx.size() == 30);
  bool ordered = true, spaced = true;
  for (size_t i = 0; i < idx.size(); ++i) ordered &= idx[i] == int32_t(i);
  for (size_t i = 1; i < times.size(); ++i) spaced &= (times[i] - times[i - 1]) == PERIOD_MS;
  CHECK(ordered);
  CHECK(spaced);
  CHECK(last_flag == 1);
  CHECK(r.mcu.state() == READY && r.resp[6] == 0);                     // completed_seq = 0
}

static void test_double_buffer_is_seamless() {
  Rig r;
  r.open();
  CHECK(r.send(r.line(10, 2000)) == OK);
  auto second = r.line(10, 2000);
  for (auto& p : second) p.v[2] += 10 * 2000;                         // nối tiếp từ điểm cuối chunk 0
  CHECK(r.send(second) == OK);
  CHECK(r.send(r.line(5, 0)) == QUEUE_FULL);                          // đã có 2 chunk
  int got = r.advance(1100);
  CHECK(got == 20);
  CHECK(r.resp[6] == 1 && r.mcu.state() == READY);
}

static void test_rejections_are_all_or_nothing() {
  Rig r;
  r.open();
  auto bad = r.line(8, 2000);
  bad[5].v[0] += 300000;                                             // một điểm nhảy 30 cm
  CHECK(r.send(bad) == STEP_TOO_LARGE);
  CHECK(r.mcu.state() == READY && r.resp[5] == -1);                  // không nhận gì
  auto far = r.line(5, 0);
  for (auto& p : far) p.v[0] += 200000;
  CHECK(r.send(far) == FIRST_JUMP_TOO_LARGE);
  auto out = r.line(3, 0);
  for (auto& p : out) p.v[2] = 1200000;                              // cao 1,2 m so với gốc
  CHECK(r.send(out) == OUT_OF_WORKSPACE);
  auto grip = r.line(3, 0, 1500);
  CHECK(r.send(grip) == BAD_GRIPPER);
  auto rot = r.line(3, 0);
  rot[1].v[3] = 3300000;                                             // |axis-angle| > pi
  CHECK(r.send(rot) == BAD_ROTATION);
  CHECK(r.send(r.line(4, 1000), -2, 0xDEADBEEF) == CRC_MISMATCH);
  CHECK(r.send(r.line(4, 1000)) == OK);
  CHECK(r.send(r.line(4, 1000), r.seq) == STALE_SEQUENCE);          // dùng lại seq
}

static void test_rotation_sign_flip_is_not_a_jump() {
  Rig r;
  r.open();
  auto pts = r.line(4, 0);
  pts[2].v[3] = -3141000;                                            // (pi,0,0) ~ (-pi,0,0)
  CHECK(r.send(pts) == OK);
  const int32_t a[3] = {0, 0, 0}, b[3] = {0, 0, 300000};
  CHECK(std::fabs(rotation_distance(a, b) - 0.3f) < 1e-4f);
}

static void test_part_out_of_order_drops_chunk() {
  Rig r;
  r.open();
  auto pts = r.line(8, 1000);
  const uint32_t crc = FrankaMcu::crc32(pts.data(), 8);
  CHECK(r.call({PROTOCOL_VERSION, OP_BEGIN, EPOCH, 0, 1, 8, int32_t(crc)}) == OK);
  std::vector<int32_t> part = {PROTOCOL_VERSION, OP_PART, EPOCH, 0, 4, 4};   // offset 4 trước offset 0
  for (int i = 0; i < 4; ++i) part.insert(part.end(), pts[4 + i].v, pts[4 + i].v + 7);
  CHECK(r.call(part) == CHUNK_INCOMPLETE);
  CHECK(r.call({PROTOCOL_VERSION, OP_COMMIT, EPOCH, 0}) == STALE_SEQUENCE);   // chunk đã bị bỏ
  CHECK(r.call({PROTOCOL_VERSION, OP_BEGIN, EPOCH, 0, 1, 8, int32_t(crc)}) == OK);
  CHECK(r.call({PROTOCOL_VERSION, OP_COMMIT, EPOCH, 0}) == CHUNK_INCOMPLETE); // thiếu gói
  std::vector<int32_t> huge = {PROTOCOL_VERSION, OP_PART, EPOCH, 0, 0, 5};
  huge.resize(6 + 5 * 7, 0);
  CHECK(r.call(huge) == BAD_MESSAGE);                                // quá MAX_REQUEST
}

static void test_watchdog_holds_and_stops_emitting() {
  Rig r;
  r.open();
  CHECK(r.send(r.line(30, 2000)) == OK);
  r.advance(300);                                                    // đang chạy, có kéo
  CHECK(r.mcu.state() == EXECUTING);
  for (int t = 0; t < 2100; t += 2) { r.now += 2; r.mcu.tick(r.now); if (r.mcu.state() == HOLD) break; }
  // không ai kéo: outbox đầy trước (0,3 s) -> HOLD vì OUTBOX_OVERFLOW
  CHECK(r.mcu.state() == HOLD && r.mcu.hold_reason() == HR_OUTBOX_OVERFLOW);
  CHECK(r.pull_all() == 0);                                          // HOLD xoá outbox: không phát lệnh trễ
  CHECK(r.send(r.line(3, 0)) == HOLD_LATCHED);
  CHECK(r.call({PROTOCOL_VERSION, OP_RESUME, EPOCH}) == OK && r.mcu.state() == READY);

  Rig q;
  q.open();
  for (int t = 0; t < 2100; t += 2) { q.now += 2; q.mcu.tick(q.now); }   // im lặng hoàn toàn
  CHECK(q.mcu.state() == HOLD && q.mcu.hold_reason() == HR_HEARTBEAT);
  CHECK(q.call({PROTOCOL_VERSION, OP_HEARTBEAT, EPOCH}) == OK && q.mcu.state() == HOLD);  // heartbeat muộn không bỏ HOLD
}

static void test_abort() {
  Rig r;
  r.open();
  r.send(r.line(30, 2000));
  r.advance(200);
  CHECK(r.call({PROTOCOL_VERSION, OP_ABORT, EPOCH}) == OK);
  CHECK(r.mcu.state() == HOLD && r.mcu.hold_reason() == HR_ABORT);
  CHECK(r.advance(500) == 0);
}

static void test_feedback_sets_start_pose() {
  Rig r;
  r.open();
  int32_t moved[6];
  std::memcpy(moved, START, sizeof(moved));
  moved[0] += 120000;                                                // tay đã ở chỗ khác 12 cm
  std::vector<int32_t> fb = {PROTOCOL_VERSION, OP_FEEDBACK, EPOCH};
  fb.insert(fb.end(), moved, moved + 6);
  CHECK(r.call(fb) == OK);
  auto pts = r.line(3, 0);                                           // chunk bắt đầu ở START (cách 12 cm)
  CHECK(r.send(pts) == OK);                                          // 12 cm < 15 cm cho phép
  moved[0] += 100000;
  fb = {PROTOCOL_VERSION, OP_FEEDBACK, EPOCH};
  fb.insert(fb.end(), moved, moved + 6);
  r.advance(400);
  CHECK(r.call(fb) == OK);
  CHECK(r.send(r.line(3, 0)) == FIRST_JUMP_TOO_LARGE);               // 22 cm
}

static void test_uptime_wraparound() {
  Rig r;
  r.now = 0xFFFFFF00u;                                               // uptime sắp quay vòng
  r.open();
  CHECK(r.send(r.line(10, 1000)) == OK);
  CHECK(r.advance(600) == 10);
}

static void test_crc_matches_zlib() {
  // python3 -c "import zlib,struct; print(hex(zlib.crc32(struct.pack('<7i',1,2,3,4,5,6,7))))" -> 0xe07d0198
  Point p = {{1, 2, 3, 4, 5, 6, 7}};
  CHECK(FrankaMcu::crc32(&p, 1) == 0xE07D0198u);
}

int main() {
  test_boot_and_open();
  test_chunk_emits_every_point_at_20hz();
  test_double_buffer_is_seamless();
  test_rejections_are_all_or_nothing();
  test_rotation_sign_flip_is_not_a_jump();
  test_part_out_of_order_drops_chunk();
  test_watchdog_holds_and_stops_emitting();
  test_abort();
  test_feedback_sets_start_pose();
  test_uptime_wraparound();
  test_crc_matches_zlib();
  std::printf("franka_mcu host tests: %d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
