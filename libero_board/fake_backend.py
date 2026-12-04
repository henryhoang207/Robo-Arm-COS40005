"""Backend giả cho test: đầu tay bám lệnh với độ trễ bậc một, ảnh là màu đơn sắc. Không cần LIBERO/GPU."""
from __future__ import annotations

import numpy as np

import contract as C

START_POS_BASE = np.array([0.45, -0.01, 0.26])   # giống tư thế đầu đo được trên LIBERO


class FakeBackend:
    def __init__(self, base_pos=(-0.6, 0.0, 0.0), success_at_step: int | None = None, max_steps: int = 800,
                 image_size: int = 32, step_delay_s: float = 0.0):
        self.step_delay_s = step_delay_s      # giả lập LIBERO thật (~45 ms/bước có render + ghi video)
        self.base = np.asarray(base_pos, dtype=np.float64)
        self.success_at_step = success_at_step
        self.max_steps = max_steps
        self.size = image_size
        self.steps = 0
        self.resets = 0
        self.actions: list[np.ndarray] = []

    def _obs(self):
        mat = C.axis_angle_to_matrix(self.rot)
        shade = (self.steps * 7) % 255
        img = np.full((self.size, self.size, 3), shade, dtype=np.uint8)
        return {'images': {'agentview': img, 'wrist': 255 - img},
                'eef_pos': self.pos.copy(), 'eef_mat': mat, 'eef_quat': np.array([1.0, 0, 0, 0]),
                'gripper_qpos': np.array([0.04, -0.04]) * (1 - self.grip) / 2,
                'gripper_qvel': np.zeros(2), 'joint_pos': np.zeros(7), 'joint_vel': np.zeros(7)}

    def reset(self, suite, task_id, init_state, seed):
        self.resets += 1
        self.steps = 0
        self.pos = self.base + START_POS_BASE
        self.rot = np.array([np.pi, 0.0, 0.0])
        self.grip = -1.0
        return self._obs(), {'task_description': f'fake {suite} task {task_id}', 'base_pos': self.base,
                             'max_steps': self.max_steps}

    def step(self, action):
        assert action.shape == (7,) and np.all(np.isfinite(action))
        if self.step_delay_s:
            import time
            time.sleep(self.step_delay_s)
        self.actions.append(action.copy())
        self.steps += 1
        self.pos = self.pos + 0.5 * (action[:3] - self.pos)
        self.rot = action[3:6].copy()
        self.grip = float(action[6])
        success = self.success_at_step is not None and self.steps >= self.success_at_step
        return self._obs(), success

    def close(self):
        pass
