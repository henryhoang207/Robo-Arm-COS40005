"""franka_ee_v1 — hợp đồng lệnh giữa runner (VENTUNO Q) / STM32 và simulation LIBERO.

Thuần Python + NumPy, không phụ thuộc LIBERO: firmware/gateway và test đều dùng chung các quy tắc ở đây.
Tài liệu đầy đủ: docs/CONTRACT_franka_ee_v1.md.

Đơn vị: mét, giây, radian. Lệnh là tư thế ĐẦU TAY TUYỆT ĐỐI trong hệ toạ độ world của LIBERO:
    [x, y, z, rx, ry, rz, gripper]
    - x, y, z: vị trí đầu tay (m), cùng hệ với robot_state.eef_pos.
    - rx, ry, rz: hướng dạng axis-angle (rad), cùng hệ với robot_state.eef_mat (hệ của bộ điều khiển OSC).
      KHÔNG dùng eef_quat của observation làm hướng lệnh: nó lệch 90° quanh trục z so với hệ bộ điều khiển.
    - gripper: [-1, 1]; -1 = mở, +1 = đóng (quy ước LIBERO).
Mỗi điểm trong chunk là một nhịp điều khiển 1/20 s.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np

CONTRACT = 'franka_ee_v1'
ACTION_DIM = 7
CONTROL_HZ = 20
DT = 1.0 / CONTROL_HZ
MAX_POINTS = 64            # tối đa điểm mỗi chunk (X-VLA ra 30)
MAX_LINE = 65_536          # byte tối đa mỗi dòng JSON trên TCP

# Mã từ chối. Số dùng cho firmware/Bridge (int8), tên dùng trong JSON.
REJECT_CODES = {
    'BAD_MESSAGE': 1,           # không phải JSON object / thiếu trường / sai kiểu
    'BAD_CONTRACT': 2,          # contract khác franka_ee_v1
    'STALE_RUN': 3,             # run_id không phải lượt hiện tại
    'STALE_SESSION': 4,         # session_id không phải phiên hiện tại
    'STALE_SEQUENCE': 5,        # sequence_id không tăng
    'STALE_OBSERVATION': 6,     # obs_id không thuộc lượt này, hoặc quá cũ
    'BAD_LENGTH': 7,            # số điểm ngoài 1..MAX_POINTS hoặc điểm không đủ 7 giá trị
    'NOT_FINITE': 8,            # NaN / Inf
    'OUT_OF_WORKSPACE': 9,      # vị trí ra ngoài vùng làm việc (tính theo gốc robot)
    'BAD_ROTATION': 10,         # |axis-angle| > pi + 1e-3
    'BAD_GRIPPER': 11,          # gripper ngoài [-1, 1]
    'FIRST_JUMP_TOO_LARGE': 12, # điểm đầu cách tư thế đo hiện tại quá xa
    'STEP_TOO_LARGE': 13,       # hai điểm liên tiếp cách nhau quá xa
    'QUEUE_FULL': 14,           # đã có đủ chunk chờ (bộ đệm đôi)
    'HOLD_LATCHED': 15,         # đang HOLD; cần RESUME hoặc RESET
    'EPISODE_ENDED': 16,        # lượt đã SUCCESS/TIMEOUT/ABORTED; cần RESET
    'NOT_AUTHENTICATED': 17,
    'BUSY': 18,                 # đã có phiên điều khiển khác
    # v1.1 — đường lệnh qua STM32 (firmware dùng cùng số)
    'CHUNK_INCOMPLETE': 19,     # MCU: thiếu gói / gói lệch thứ tự
    'CRC_MISMATCH': 20,         # MCU: CRC của chunk không khớp
    'WRONG_PATH': 21,           # gửi ACTION_CHUNK trên phiên "mcu" hoặc SETPOINT trên phiên "direct"
    'RESETTING': 22,            # Backend đang dựng lại scene; đọc lại trạng thái rồi thử sau
}

PATHS = ('direct', 'mcu')       # direct: runner gửi chunk thẳng; mcu: STM32 phát từng điểm (SETPOINT)
STREAM_CAPACITY = 2 * MAX_POINTS  # SETPOINT chờ tối đa phía server = 2 chunk (bộ đệm đôi của firmware).
# Không đặt nhỏ: LIBERO trên laptop chậm hơn thời gian thực (spatial ~63 ms/bước > 50 ms), nên ở lockstep sim
# chạy chậm hơn nhịp 20 Hz của STM32. Hàng chờ 10 điểm từng làm lượt chạy trên board dừng vì QUEUE_FULL (26/11).

DEFAULT_LIMITS = {
    # Hộp vùng làm việc theo HỆ GỐC ROBOT (eef_pos - robot_base_pos). Đo 23/11: tư thế ban đầu ở
    # cả 4 bộ bài là (0.45, -0.01, 0.25..0.28). Tầm với Franka ~0.855 m.
    'workspace_min_m': [0.05, -0.60, -0.15],
    'workspace_max_m': [0.90, 0.60, 0.95],
    'max_reach_m': 0.95,
    'max_step_pos_m': 0.05,       # giữa 2 điểm liên tiếp (= 1.0 m/s ở 20 Hz)
    'max_step_rot_rad': 0.35,     # giữa 2 điểm liên tiếp (= 7 rad/s)
    'max_first_pos_m': 0.15,      # điểm đầu so với tư thế đo lúc nhận chunk
    'max_first_rot_rad': 0.80,
    'max_obs_age_s': 15.0,        # tuổi tối đa của observation (thời gian SIM) mà chunk dựa vào
}


class ContractError(ValueError):
    def __init__(self, code: str, reason: str):
        assert code in REJECT_CODES, code
        super().__init__(f'{code}: {reason}')
        self.code = code
        self.reason = reason

    def reply(self, **extra) -> dict:
        return {'type': 'REJECTED', 'code': self.code, 'code_num': REJECT_CODES[self.code],
                'reason': self.reason, **extra}


@dataclass(frozen=True)
class Chunk:
    sequence_id: int
    obs_id: int
    points: np.ndarray      # (N, 7) float64
    source: str = 'runner'
    label: str = ''


# ---------- hình học ----------

def axis_angle_to_matrix(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    angle = float(np.linalg.norm(v))
    if angle < 1e-12:
        return np.eye(3)
    k = v / angle
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(angle) * K + (1 - math.cos(angle)) * (K @ K)


def matrix_to_axis_angle(R) -> np.ndarray:
    R = np.asarray(R, dtype=np.float64).reshape(3, 3)
    cos = max(-1.0, min(1.0, (np.trace(R) - 1) / 2))
    angle = math.acos(cos)
    if angle < 1e-9:
        return np.zeros(3)
    if math.pi - angle < 1e-4:
        # gần pi: lấy trục từ phần đối xứng
        M = (R + np.eye(3)) / 2
        i = int(np.argmax(np.diag(M)))
        axis = M[:, i] / math.sqrt(max(M[i, i], 1e-12))
        return axis / np.linalg.norm(axis) * angle
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]]) / (2 * math.sin(angle))
    return axis * angle


def rotation_distance(a, b) -> float:
    """Góc (rad) giữa hai hướng axis-angle; đúng cả khi vector nhảy qua ±pi."""
    Ra, Rb = axis_angle_to_matrix(a), axis_angle_to_matrix(b)
    cos = max(-1.0, min(1.0, (np.trace(Ra.T @ Rb) - 1) / 2))
    return math.acos(cos)


# ---------- kiểm tra ----------

def _int(obj, key, lo, hi, code='BAD_MESSAGE'):
    value = obj.get(key)
    if type(value) is not int or not lo <= value <= hi:
        raise ContractError(code, f'{key} must be an integer in [{lo}, {hi}]')
    return value


def check_context(obj: Any, run_id: str, session_id: str) -> None:
    if not isinstance(obj, dict):
        raise ContractError('BAD_MESSAGE', 'Expected a JSON object')
    if obj.get('contract') != CONTRACT:
        raise ContractError('BAD_CONTRACT', f'contract must be "{CONTRACT}"')
    if obj.get('session_id') != session_id:
        raise ContractError('STALE_SESSION', 'Wrong or old session_id; read WELCOME/STATE again')
    if obj.get('run_id') != run_id:
        raise ContractError('STALE_RUN', 'Wrong or old run_id; read STATE after RESET')


def parse_chunk(obj: dict, *, last_sequence: int) -> Chunk:
    """Kiểm tra cú pháp + từng điểm độc lập (không cần trạng thái robot)."""
    seq = _int(obj, 'sequence_id', 0, 2**32 - 1)
    if seq <= last_sequence:
        raise ContractError('STALE_SEQUENCE', f'sequence_id {seq} must be > {last_sequence}')
    obs_id = _int(obj, 'obs_id', 0, 2**63 - 1)
    raw = obj.get('points')
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_POINTS:
        raise ContractError('BAD_LENGTH', f'points must be a list of 1..{MAX_POINTS} items')
    for p in raw:
        if (not isinstance(p, list) or len(p) != ACTION_DIM
                or any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in p)):
            raise ContractError('BAD_LENGTH', f'each point must be a list of {ACTION_DIM} numbers')
    pts = np.asarray(raw, dtype=np.float64)
    if not np.all(np.isfinite(pts)):
        raise ContractError('NOT_FINITE', 'points contain NaN or Inf')
    if np.any(np.linalg.norm(pts[:, 3:6], axis=1) > math.pi + 1e-3):
        raise ContractError('BAD_ROTATION', 'axis-angle norm must be <= pi')
    if np.any(np.abs(pts[:, 6]) > 1.0 + 1e-9):
        raise ContractError('BAD_GRIPPER', 'gripper must be in [-1, 1] (-1 open, +1 close)')
    source = obj.get('source', 'runner')
    label = obj.get('label', '')
    if not isinstance(source, str) or len(source) > 32 or not isinstance(label, str) or len(label) > 80:
        raise ContractError('BAD_MESSAGE', 'source/label must be short strings')
    return Chunk(seq, obs_id, pts, source, label)


def parse_setpoint(obj: dict, *, last: tuple[int, int]) -> dict:
    """SETPOINT (v1.1): một điểm do STM32 phát ra, gateway trên IQ8 chuyển tới simulation.

    Thứ tự bắt buộc: cùng sequence_id thì index tăng đúng 1; sequence_id mới thì bắt đầu từ index 0.
    """
    seq = _int(obj, 'sequence_id', 0, 2**32 - 1)
    index = _int(obj, 'index', 0, MAX_POINTS - 1)
    last_seq, last_index = last
    if not ((seq == last_seq and index == last_index + 1) or (seq > last_seq and index == 0)):
        raise ContractError('STALE_SEQUENCE',
                            f'setpoint ({seq},{index}) does not follow ({last_seq},{last_index})')
    is_last = obj.get('last')
    if type(is_last) is not bool:
        raise ContractError('BAD_MESSAGE', 'last must be boolean')
    p = obj.get('point')
    if (not isinstance(p, list) or len(p) != ACTION_DIM
            or any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in p)):
        raise ContractError('BAD_LENGTH', f'point must be a list of {ACTION_DIM} numbers')
    point = np.asarray(p, dtype=np.float64)
    if not np.all(np.isfinite(point)):
        raise ContractError('NOT_FINITE', 'point contains NaN or Inf')
    if np.linalg.norm(point[3:6]) > math.pi + 1e-3:
        raise ContractError('BAD_ROTATION', 'axis-angle norm must be <= pi')
    if abs(point[6]) > 1.0 + 1e-9:
        raise ContractError('BAD_GRIPPER', 'gripper must be in [-1, 1]')
    obs_id = obj.get('obs_id')
    if index == 0:
        obs_id = _int(obj, 'obs_id', 0, 2**63 - 1)
    mcu_ms = obj.get('mcu_ms', 0)
    if type(mcu_ms) is not int:
        raise ContractError('BAD_MESSAGE', 'mcu_ms must be an integer')
    return {'seq': seq, 'index': index, 'last': is_last, 'point': point, 'obs_id': obs_id, 'mcu_ms': mcu_ms}


def check_point(point: np.ndarray, *, base_pos, prev_pos, prev_rot, limits: dict, first: bool) -> None:
    """Kiểm tra một điểm: vùng làm việc + bước so với điểm trước (điểm đầu chunk dùng giới hạn 'first')."""
    rel = point[:3] - np.asarray(base_pos, dtype=np.float64)
    if (np.any(rel < np.asarray(limits['workspace_min_m'])) or np.any(rel > np.asarray(limits['workspace_max_m']))
            or np.linalg.norm(rel) > limits['max_reach_m']):
        raise ContractError('OUT_OF_WORKSPACE', f'point at base-frame {np.round(rel, 3).tolist()} is outside the workspace')
    d = float(np.linalg.norm(point[:3] - np.asarray(prev_pos)))
    r = rotation_distance(point[3:6], prev_rot)
    if first and (d > limits['max_first_pos_m'] or r > limits['max_first_rot_rad']):
        raise ContractError('FIRST_JUMP_TOO_LARGE', f'first point is {d:.3f} m / {r:.3f} rad from the start pose')
    if not first and (d > limits['max_step_pos_m'] or r > limits['max_step_rot_rad']):
        raise ContractError('STEP_TOO_LARGE', f'setpoint moves {d:.3f} m / {r:.3f} rad from the previous one')


def check_motion(points: np.ndarray, *, base_pos, start_pos, start_rot, limits: dict) -> None:
    """Kiểm tra vùng làm việc + bước nhảy. start_* là tư thế bắt đầu của chunk
    (tư thế đo hiện tại, hoặc điểm cuối của chunk đang chờ trước nó)."""
    base = np.asarray(base_pos, dtype=np.float64)
    rel = points[:, :3] - base
    lo, hi = np.asarray(limits['workspace_min_m']), np.asarray(limits['workspace_max_m'])
    bad = np.where(np.any(rel < lo, axis=1) | np.any(rel > hi, axis=1)
                   | (np.linalg.norm(rel, axis=1) > limits['max_reach_m']))[0]
    if bad.size:
        i = int(bad[0])
        raise ContractError('OUT_OF_WORKSPACE',
                            f'point {i} at base-frame {np.round(rel[i], 3).tolist()} is outside the workspace')
    d0 = float(np.linalg.norm(points[0, :3] - np.asarray(start_pos)))
    r0 = rotation_distance(points[0, 3:6], start_rot)
    if d0 > limits['max_first_pos_m'] or r0 > limits['max_first_rot_rad']:
        raise ContractError('FIRST_JUMP_TOO_LARGE',
                            f'first point is {d0:.3f} m / {r0:.3f} rad from the start pose')
    for i in range(1, len(points)):
        d = float(np.linalg.norm(points[i, :3] - points[i - 1, :3]))
        r = rotation_distance(points[i, 3:6], points[i - 1, 3:6])
        if d > limits['max_step_pos_m'] or r > limits['max_step_rot_rad']:
            raise ContractError('STEP_TOO_LARGE', f'step {i - 1}->{i} moves {d:.3f} m / {r:.3f} rad')
