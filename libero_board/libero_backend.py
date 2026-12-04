"""Backend thật: bọc lerobot LiberoEnv (LIBERO + robosuite, tay Franka) ở chế độ điều khiển tuyệt đối.

Chỉ chạy trong venv ~/libero của WSL (Python 3.12, lerobot 0.6.1, hf-libero, robosuite 1.4.0).
Cần biến môi trường render: MUJOCO_GL=egl PYOPENGL_PLATFORM=egl (xem docs/HUONG_DAN_VI.md).
"""
from __future__ import annotations

import numpy as np


class LiberoBackend:
    def __init__(self, image_size: int = 256, max_steps: int = 800):
        # import muộn để test với FakeBackend không cần LIBERO
        from lerobot.envs.libero import LiberoEnv, _get_suite
        self._LiberoEnv = LiberoEnv
        self._get_suite = _get_suite
        self.image_size = image_size
        self.max_steps = max_steps
        self.env = None

    def _convert(self, obs: dict) -> dict:
        rs = obs['robot_state']
        px = obs['pixels']
        return {
            # Ảnh RAW của LIBERO (agentview_image / robot0_eye_in_hand_image), CHƯA lật.
            # Giống hệt ảnh mà lerobot LiberoEnv đưa cho policy; X-VLA tự lật ảnh agentview trong bộ tiền xử lý.
            'images': {'agentview': np.array(px['image'], dtype=np.uint8, copy=True, order='C'),
                       'wrist': np.array(px['image2'], dtype=np.uint8, copy=True, order='C')},
            'eef_pos': np.asarray(rs['eef']['pos'], dtype=np.float64).copy(),
            'eef_mat': np.asarray(rs['eef']['mat'], dtype=np.float64).copy(),   # hệ của bộ điều khiển OSC
            'eef_quat': np.asarray(rs['eef']['quat'], dtype=np.float64).copy(), # hệ site, KHÔNG dùng làm lệnh
            'gripper_qpos': np.asarray(rs['gripper']['qpos'], dtype=np.float64).copy(),
            'gripper_qvel': np.asarray(rs['gripper']['qvel'], dtype=np.float64).copy(),
            'joint_pos': np.asarray(rs['joints']['pos'], dtype=np.float64).copy(),
            'joint_vel': np.asarray(rs['joints']['vel'], dtype=np.float64).copy(),
        }

    def reset(self, suite: str, task_id: int, init_state: int, seed: int):
        self.close()
        task_suite = self._get_suite(suite)
        self.env = self._LiberoEnv(task_suite, task_id, suite, obs_type='pixels_agent_pos',
                                   control_mode='absolute', episode_length=self.max_steps,
                                   observation_width=self.image_size, observation_height=self.image_size,
                                   episode_index=init_state)
        obs, _ = self.env.reset(seed=seed)
        robot = self.env._env.robots[0]
        info = {'task_description': self.env.task_description,
                'base_pos': np.asarray(robot.base_pos, dtype=np.float64),
                'max_steps': self.max_steps}
        return self._convert(obs), info

    def step(self, action: np.ndarray):
        obs, _reward, _terminated, _truncated, info = self.env.step(np.asarray(action, dtype=np.float64))
        return self._convert(obs), bool(info.get('is_success', False))

    def close(self):
        if self.env is not None:
            try:
                self.env.close()
            finally:
                self.env = None
