#include "franka_mcu.h"

#include <cmath>
#include <cstring>

namespace franka {

namespace {

void axis_angle_to_matrix(const int32_t* v_urad, float R[9]) {
  const float x = v_urad[0] * 1e-6f, y = v_urad[1] * 1e-6f, z = v_urad[2] * 1e-6f;
  const float angle = std::sqrt(x * x + y * y + z * z);
  if (angle < 1e-9f) {
    const float I[9] = {1, 0, 0, 0, 1, 0, 0, 0, 1};
    std::memcpy(R, I, sizeof(I));
    return;
  }
  const float kx = x / angle, ky = y / angle, kz = z / angle;
  const float s = std::sin(angle), c = std::cos(angle), t = 1.0f - c;
  R[0] = c + kx * kx * t;      R[1] = kx * ky * t - kz * s; R[2] = kx * kz * t + ky * s;
  R[3] = ky * kx * t + kz * s; R[4] = c + ky * ky * t;      R[5] = ky * kz * t - kx * s;
  R[6] = kz * kx * t - ky * s; R[7] = kz * ky * t + kx * s; R[8] = c + kz * kz * t;
}

int64_t sq(int64_t v) { return v * v; }

int64_t dist2_um(const int32_t* a, const int32_t* b) {
  return sq(int64_t(a[0]) - b[0]) + sq(int64_t(a[1]) - b[1]) + sq(int64_t(a[2]) - b[2]);
}

bool within(int64_t d2, int32_t limit) { return d2 <= sq(limit); }

}  // namespace

float rotation_distance(const int32_t* a_urad, const int32_t* b_urad) {
  float A[9], B[9];
  axis_angle_to_matrix(a_urad, A);
  axis_angle_to_matrix(b_urad, B);
  // trace(A^T B)
  float tr = 0;
  for (int i = 0; i < 9; ++i) tr += A[i] * B[i];
  float c = (tr - 1.0f) * 0.5f;
  if (c > 1.0f) c = 1.0f;
  if (c < -1.0f) c = -1.0f;
  return std::acos(c);
}

uint32_t FrankaMcu::crc32(const Point* pts, int n) {
  uint32_t crc = 0xFFFFFFFFu;
  for (int i = 0; i < n; ++i) {
    for (int k = 0; k < ACTION_DIM; ++k) {
      const uint32_t w = static_cast<uint32_t>(pts[i].v[k]);
      for (int b = 0; b < 4; ++b) {
        crc ^= (w >> (8 * b)) & 0xFFu;
        for (int bit = 0; bit < 8; ++bit) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
      }
    }
  }
  return ~crc;
}

void FrankaMcu::clear_motion() {
  q_head_ = q_len_ = 0;
  index_ = 0;
  o_head_ = o_len_ = 0;
  asm_active_ = false;
}

void FrankaMcu::enter_hold(HoldReason why) {
  if (state_ != HOLD) hold_reason_ = why;
  state_ = HOLD;
  clear_motion();
}

size_t FrankaMcu::header(int32_t* r, Code code) const {
  r[0] = PROTOCOL_VERSION;
  r[1] = code;
  r[2] = state_;
  r[3] = epoch_;
  r[4] = hold_reason_;
  r[5] = accepted_seq_;
  r[6] = completed_seq_;
  r[7] = q_len_;
  r[8] = o_len_;
  return RESPONSE_HEADER;
}

bool FrankaMcu::in_workspace(const int32_t* p) const {
  int32_t rel[3];
  for (int i = 0; i < 3; ++i) {
    rel[i] = p[i] - base_um_[i];
    if (rel[i] < lim_.workspace_min_um[i] || rel[i] > lim_.workspace_max_um[i]) return false;
  }
  return within(sq(rel[0]) + sq(rel[1]) + sq(rel[2]), lim_.max_reach_um);
}

void FrankaMcu::start_pose(int32_t out[6]) const {
  if (q_len_ > 0) {
    const Chunk& last = queue_[(q_head_ + q_len_ - 1) % QUEUE_CAPACITY];
    std::memcpy(out, last.pts[last.n - 1].v, 6 * sizeof(int32_t));
  } else {
    std::memcpy(out, measured_, 6 * sizeof(int32_t));
  }
}

Code FrankaMcu::validate(const Chunk& c) const {
  for (int i = 0; i < c.n; ++i) {
    const int32_t* p = c.pts[i].v;
    if (!within(sq(p[3]) + sq(p[4]) + sq(p[5]), lim_.max_rot_norm_urad)) return BAD_ROTATION;
    if (p[6] < -lim_.gripper_abs_max || p[6] > lim_.gripper_abs_max) return BAD_GRIPPER;
  }
  for (int i = 0; i < c.n; ++i)
    if (!in_workspace(c.pts[i].v)) return OUT_OF_WORKSPACE;
  int32_t start[6];
  start_pose(start);
  if (!within(dist2_um(c.pts[0].v, start), lim_.max_first_pos_um) ||
      rotation_distance(c.pts[0].v + 3, start + 3) > lim_.max_first_rot_urad * 1e-6f)
    return FIRST_JUMP_TOO_LARGE;
  for (int i = 1; i < c.n; ++i) {
    if (!within(dist2_um(c.pts[i].v, c.pts[i - 1].v), lim_.max_step_pos_um) ||
        rotation_distance(c.pts[i].v + 3, c.pts[i - 1].v + 3) > lim_.max_step_rot_urad * 1e-6f)
      return STEP_TOO_LARGE;
  }
  return OK;
}

void FrankaMcu::tick(uint32_t now) {
  if (!booted_) {
    booted_ = true;
    boot_ms_ = now;
  }
  if (state_ == HOLD) return;
  if (uint32_t(now - last_contact_ms_) > HEARTBEAT_TIMEOUT_MS) {
    enter_hold(HR_HEARTBEAT);
    return;
  }
  if (state_ != EXECUTING) return;
  // Emit every due point (int32 subtraction survives uptime wrap-around).
  while (state_ == EXECUTING && int32_t(now - next_emit_ms_) >= 0) {
    if (o_len_ >= OUTBOX_CAPACITY) {   // the IQ8 is not pulling fast enough: late commands must not pile up
      enter_hold(HR_OUTBOX_OVERFLOW);
      return;
    }
    Chunk& c = queue_[q_head_];
    Setpoint& s = outbox_[(o_head_ + o_len_) % OUTBOX_CAPACITY];
    s.seq = c.seq;
    s.index = index_;
    s.last = (index_ == c.n - 1) ? 1 : 0;
    s.mcu_ms = next_emit_ms_;          // due time on the 20 Hz schedule (real delay <= tick period)
    s.p = c.pts[index_];
    ++o_len_;
    ++emitted_total_;
    next_emit_ms_ += PERIOD_MS;
    if (++index_ >= c.n) {
      completed_seq_ = c.seq;
      q_head_ = (q_head_ + 1) % QUEUE_CAPACITY;
      --q_len_;
      index_ = 0;
      if (q_len_ == 0) state_ = READY;   // the next chunk (if any) follows with no gap
    }
  }
}

size_t FrankaMcu::dispatch(const int32_t* req, size_t n, int32_t* resp, uint32_t now) {
  tick(now);
  auto fail = [&](Code code) {
    if (code != OK) ++rejected_total_;
    return header(resp, code);
  };
  if (n < 3 || n > MAX_REQUEST) return fail(BAD_MESSAGE);
  if (req[0] != PROTOCOL_VERSION) return fail(BAD_CONTRACT);
  const int32_t op = req[1];

  if (op == OP_PROBE) {
    if (n != 3) return fail(BAD_MESSAGE);
    size_t k = header(resp, OK);
    resp[k++] = FIRMWARE_VERSION;
    resp[k++] = int32_t(now - boot_ms_);
    resp[k++] = int32_t(emitted_total_);
    resp[k++] = int32_t(rejected_total_);
    return k;
  }

  if (op == OP_OPEN) {
    if (n != 12 || req[2] <= 0) return fail(BAD_MESSAGE);
    if (req[2] == epoch_) return fail(STALE_RUN);       // an old epoch is never reused
    int32_t base[3] = {req[3], req[4], req[5]};
    int32_t pose[6];
    std::memcpy(pose, req + 6, sizeof(pose));
    int32_t old_base[3];
    std::memcpy(old_base, base_um_, sizeof(old_base));
    std::memcpy(base_um_, base, sizeof(base));
    if (!in_workspace(pose)) {
      std::memcpy(base_um_, old_base, sizeof(old_base));
      return fail(OUT_OF_WORKSPACE);
    }
    epoch_ = req[2];
    std::memcpy(measured_, pose, sizeof(pose));
    clear_motion();
    accepted_seq_ = completed_seq_ = -1;
    state_ = READY;
    hold_reason_ = HR_NONE;
    last_contact_ms_ = now;
    return header(resp, OK);
  }

  if (epoch_ == 0 || req[2] != epoch_) return fail(STALE_RUN);

  switch (op) {
    case OP_HEARTBEAT:
      if (n != 3) return fail(BAD_MESSAGE);
      last_contact_ms_ = now;   // a late heartbeat does not clear HOLD
      return header(resp, OK);

    case OP_ABORT:
      if (n != 3) return fail(BAD_MESSAGE);
      enter_hold(HR_ABORT);
      return header(resp, OK);

    case OP_RESUME:
      if (n != 3) return fail(BAD_MESSAGE);
      if (state_ == HOLD) {
        clear_motion();
        state_ = READY;
        hold_reason_ = HR_NONE;
      }
      last_contact_ms_ = now;
      return header(resp, OK);

    case OP_FEEDBACK:
      if (n != 9) return fail(BAD_MESSAGE);
      std::memcpy(measured_, req + 3, sizeof(measured_));
      if (state_ != HOLD) last_contact_ms_ = now;
      return header(resp, OK);

    case OP_PULL: {
      if (n != 3) return fail(BAD_MESSAGE);
      if (state_ != HOLD) last_contact_ms_ = now;
      size_t k = header(resp, OK);
      if (o_len_ == 0) {
        resp[k++] = 0;
        for (int i = 0; i < 4 + ACTION_DIM; ++i) resp[k++] = 0;
        return k;
      }
      const Setpoint& s = outbox_[o_head_];
      o_head_ = (o_head_ + 1) % OUTBOX_CAPACITY;
      --o_len_;
      resp[8] = o_len_;   // the header shows the outbox after this pull
      resp[k++] = 1;
      resp[k++] = s.seq;
      resp[k++] = s.index;
      resp[k++] = s.last;
      resp[k++] = int32_t(s.mcu_ms);
      for (int i = 0; i < ACTION_DIM; ++i) resp[k++] = s.p.v[i];
      return k;
    }

    case OP_BEGIN: {
      if (n != 7) return fail(BAD_MESSAGE);
      if (state_ == HOLD) return fail(HOLD_LATCHED);
      const int32_t seq = req[3], points = req[5];
      if (seq <= accepted_seq_) return fail(STALE_SEQUENCE);
      if (points < 1 || points > MAX_POINTS) return fail(BAD_LENGTH);
      asm_.seq = seq;
      asm_.n = 0;
      asm_obs_ = req[4];
      asm_expected_ = points;
      asm_crc_ = static_cast<uint32_t>(req[6]);
      asm_active_ = true;
      last_contact_ms_ = now;
      return header(resp, OK);
    }

    case OP_PART: {
      if (n < 6 + ACTION_DIM) return fail(BAD_MESSAGE);
      if (state_ == HOLD) return fail(HOLD_LATCHED);
      const int32_t seq = req[3], offset = req[4], count = req[5];
      if (!asm_active_ || seq != asm_.seq) return fail(STALE_SEQUENCE);
      if (count < 1 || count > MAX_POINTS_PER_PART || n != size_t(6 + count * ACTION_DIM) ||
          offset != asm_.n || offset + count > asm_expected_) {
        asm_active_ = false;               // out-of-order part: drop the whole chunk, the IQ8 must resend from BEGIN
        return fail(CHUNK_INCOMPLETE);
      }
      for (int i = 0; i < count; ++i)
        std::memcpy(asm_.pts[offset + i].v, req + 6 + i * ACTION_DIM, sizeof(Point));
      asm_.n += count;
      last_contact_ms_ = now;
      return header(resp, OK);
    }

    case OP_COMMIT: {
      if (n != 4) return fail(BAD_MESSAGE);
      if (state_ == HOLD) return fail(HOLD_LATCHED);
      if (!asm_active_ || req[3] != asm_.seq) return fail(STALE_SEQUENCE);
      asm_active_ = false;
      if (asm_.n != asm_expected_) return fail(CHUNK_INCOMPLETE);
      if (crc32(asm_.pts, asm_.n) != asm_crc_) return fail(CRC_MISMATCH);
      if (q_len_ >= QUEUE_CAPACITY) return fail(QUEUE_FULL);
      const Code v = validate(asm_);
      if (v != OK) return fail(v);
      Chunk& slot = queue_[(q_head_ + q_len_) % QUEUE_CAPACITY];
      slot.seq = asm_.seq;
      slot.n = asm_.n;
      std::memcpy(slot.pts, asm_.pts, sizeof(Point) * asm_.n);
      ++q_len_;
      accepted_seq_ = asm_.seq;
      if (state_ == READY) {
        state_ = EXECUTING;
        index_ = 0;
        next_emit_ms_ = now;            // the first point is emitted on the next tick
      }
      last_contact_ms_ = now;
      return header(resp, OK);
    }

    default:
      return fail(BAD_MESSAGE);
  }
}

}  // namespace franka
