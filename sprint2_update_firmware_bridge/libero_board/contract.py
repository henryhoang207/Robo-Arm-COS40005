"""franka_ee_v1 — command contract between the runner (VENTUNO Q) / STM32 and the LIBERO simulation.

Pure Python + NumPy, no LIBERO dependency: the firmware, the gateway and the tests all share these rules.
Full document: docs/CONTRACT_franka_ee_v1.md.

Units: metres, seconds, radians. A command is an ABSOLUTE END-EFFECTOR pose in the LIBERO world frame:
    [x, y, z, rx, ry, rz, gripper]
    - x, y, z: end-effector position (m), same frame as robot_state.eef_pos.
    - rx, ry, rz: axis-angle orientation (rad), same frame as robot_state.eef_mat (the OSC controller frame).
      Do NOT use the observation eef_quat as a command: it is rotated 90° about z from the controller frame.
    - gripper: [-1, 1]; -1 = open, +1 = closed (LIBERO convention).
Each point of a chunk is one 1/20 s control step.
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
MAX_POINTS = 64            # max points per chunk (X-VLA produces 30)
MAX_LINE = 65_536          # max bytes per JSON line on TCP

# Reject codes. Numbers are used by the firmware/Bridge (int8), names in JSON.
REJECT_CODES = {
    'BAD_MESSAGE': 1,           # not a JSON object / missing field / wrong type
    'BAD_CONTRACT': 2,          # contract is not franka_ee_v1
    'STALE_RUN': 3,             # run_id is not the current episode
    'STALE_SESSION': 4,         # session_id is not the current session
    'STALE_SEQUENCE': 5,        # sequence_id did not increase
    'STALE_OBSERVATION': 6,     # obs_id is not from this episode, or is too old
    'BAD_LENGTH': 7,            # number of points outside 1..MAX_POINTS, or a point without 7 values
    'NOT_FINITE': 8,            # NaN / Inf
    'OUT_OF_WORKSPACE': 9,      # position outside the workspace (relative to the robot base)
    'BAD_ROTATION': 10,         # |axis-angle| > pi + 1e-3
    'BAD_GRIPPER': 11,          # gripper outside [-1, 1]
    'FIRST_JUMP_TOO_LARGE': 12, # first point too far from the current measured pose
    'STEP_TOO_LARGE': 13,       # two consecutive points too far apart
    'QUEUE_FULL': 14,           # enough chunks already waiting (double buffer)
    'HOLD_LATCHED': 15,         # in HOLD; needs RESUME or RESET
    'EPISODE_ENDED': 16,        # episode is SUCCESS/TIMEOUT/ABORTED; needs RESET
    'NOT_AUTHENTICATED': 17,
    'BUSY': 18,                 # another control session exists
    # v1.1 — command path through the STM32 (same numbers in the firmware)
    'CHUNK_INCOMPLETE': 19,     # MCU: missing or out-of-order part
    'CRC_MISMATCH': 20,         # MCU: chunk CRC does not match
    'WRONG_PATH': 21,           # ACTION_CHUNK on an "mcu" session, or SETPOINT on a "direct" session
    'RESETTING': 22,            # the backend is rebuilding the scene; read the state again, then retry
}

PATHS = ('direct', 'mcu')       # direct: the runner sends whole chunks; mcu: the STM32 emits point by point (SETPOINT)
STREAM_CAPACITY = 2 * MAX_POINTS  # max SETPOINTs waiting on the server = 2 chunks (the firmware double buffer).
# Do not lower it: LIBERO on the laptop is slower than real time (spatial ~63 ms/step > 50 ms), so in lockstep
# the simulation lags the STM32 20 Hz pace. A 10-point queue once stopped a board run with QUEUE_FULL (26 Nov).

DEFAULT_LIMITS = {
    # Workspace box in the ROBOT BASE FRAME (eef_pos - robot_base_pos). Measured 23 Nov: the initial pose in
    # all 4 suites is (0.45, -0.01, 0.25..0.28). Franka reach is ~0.855 m.
    'workspace_min_m': [0.05, -0.60, -0.15],
    'workspace_max_m': [0.90, 0.60, 0.95],
    'max_reach_m': 0.95,
    'max_step_pos_m': 0.05,       # between 2 consecutive points (= 1.0 m/s at 20 Hz)
    'max_step_rot_rad': 0.35,     # between 2 consecutive points (= 7 rad/s)
    'max_first_pos_m': 0.15,      # first point against the pose measured when the chunk arrives
    'max_first_rot_rad': 0.80,
    'max_obs_age_s': 15.0,        # max age of the observation (SIM time) the chunk is based on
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


# ---------- geometry ----------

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
        # near pi: take the axis from the symmetric part
        M = (R + np.eye(3)) / 2
        i = int(np.argmax(np.diag(M)))
        axis = M[:, i] / math.sqrt(max(M[i, i], 1e-12))
        return axis / np.linalg.norm(axis) * angle
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]]) / (2 * math.sin(angle))
    return axis * angle


def rotation_distance(a, b) -> float:
    """Angle (rad) between two axis-angle orientations; also correct when the vector jumps across ±pi."""
    Ra, Rb = axis_angle_to_matrix(a), axis_angle_to_matrix(b)
    cos = max(-1.0, min(1.0, (np.trace(Ra.T @ Rb) - 1) / 2))
    return math.acos(cos)


# ---------- checks ----------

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
    """Checks the syntax and each point on its own (no robot state needed)."""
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
    """SETPOINT (v1.1): one point emitted by the STM32 and forwarded to the simulation by the IQ8 gateway.

    Required order: same sequence_id -> index increases by exactly 1; new sequence_id -> starts at index 0.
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
    """Checks one point: workspace + step from the previous point (the first point of a chunk uses the 'first' limits)."""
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
    """Checks the workspace and the step sizes. start_* is the pose the chunk starts from
    (the current measured pose, or the last point of the chunk waiting before it)."""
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
