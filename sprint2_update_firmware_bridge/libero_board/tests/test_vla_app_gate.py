"""Cổng STM32 trong app VLA NPU (vla_app/stm32_link/gate.py), chạy với lõi firmware thật (FakeMcu)."""
from pathlib import Path
import sys
import time
import types
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'vla_app' / 'stm32_link')]
import gate as G  # noqa: E402
from mcu_link import FakeMcu, McuError  # noqa: E402

CFG = {'enabled': True, 'base_pos_m': [-0.66, 0.0, 0.912], 'if_rejected': 'block', 'if_unavailable': 'pass'}
POS = np.array([-0.21, 0.0, 1.17], dtype=np.float32)
MAT = np.diag([1.0, -1.0, -1.0]).astype(np.float32)          # gripper hướng xuống (góc pi)


def chunk(n=30, step=0.005):
    pts = np.zeros((n, 7), dtype=np.float32)
    pts[:, :3] = POS + np.arange(1, n + 1)[:, None] * [step, 0, 0]
    pts[:, 3] = np.pi
    pts[:, 6] = -1
    return pts


def jump():
    pts = chunk(step=0.002)
    pts[15:, 0] += 0.06                 # một bước 62 mm giữa chunk (giới hạn 50 mm)
    return pts


class FakeEngine:
    def __init__(self):
        self.out = chunk()

    def infer_chunk(self, *_a, **_k):
        return self.out, {'total_ms': 350.0}

    def status_dict(self):
        return {'ok': True}


def attach(call, **cfg):
    seen = {}
    xm = types.SimpleNamespace(run_tcp_server=lambda engine, port: seen.update(engine=engine, port=port))
    G.attach(xm, {**CFG, **cfg}, call)
    real = FakeEngine()
    xm.run_tcp_server(real, port=8766)
    return real, seen['engine']


class GateTest(unittest.TestCase):
    def setUp(self):
        self.mcu = FakeMcu()
        self.addCleanup(self.mcu.close)

    def attach(self, call, **cfg):
        real, eng = attach(call, **cfg)
        self.addCleanup(lambda: eng._gate.gw and eng._gate.gw.stop_pump())   # trước khi giải phóng MCU giả
        return real, eng

    def infer(self, eng):
        return eng.infer_chunk(None, None, 'task', POS, MAT, x1=None, domain_id=3, steps=10, flip_view0=True)

    def test_ok_chunk_unchanged_and_played_back_at_20hz(self):
        real, eng = self.attach(self.mcu.call)
        out, tm = self.infer(eng)
        self.assertIs(out, real.out)
        self.assertIn('stm32_ms', tm)
        time.sleep(1.9)
        st = real.status_dict()['stm32']
        self.assertEqual((st['chunks_accepted'], st['chunks_rejected'], st['chunks_unchecked']), (1, 0, 0))
        self.assertEqual((st['last_playback']['points'], st['last_playback']['mismatch']), (30, 0))
        self.assertAlmostEqual(st['last_playback']['gap_median_ms'], 50, delta=8)
        self.assertEqual((st['state'], st['hold_reason']), ('HOLD', 'ABORT'))

    def test_bad_chunks_blocked_then_good_chunk_passes(self):
        real, eng = self.attach(self.mcu.call)
        for make, code in ((jump, 'STEP_TOO_LARGE'),
                           (lambda: chunk() + np.array([0.3, 0, 0, 0, 0, 0, 0]), 'FIRST_JUMP_TOO_LARGE'),
                           (lambda: chunk(step=0.04), 'OUT_OF_WORKSPACE'),
                           (lambda: chunk() * np.nan, 'NOT_FINITE')):
            real.out = make()
            with self.assertRaisesRegex(G.ChunkRejected, code):
                self.infer(eng)
        real.out = chunk()
        self.assertIn('stm32_ms', self.infer(eng)[1])
        self.assertEqual(real.status_dict()['stm32']['chunks_rejected'], 4)

    def test_new_chunk_while_previous_is_still_playing(self):
        real, eng = self.attach(self.mcu.call)
        for _ in range(5):
            self.infer(eng)
            time.sleep(0.2)
        self.assertEqual(real.status_dict()['stm32']['chunks_accepted'], 5)

    def test_start_pose_outside_workspace_is_rejected(self):
        _, eng = self.attach(self.mcu.call, base_pos_m=[5.0, 0, 0])
        with self.assertRaisesRegex(G.ChunkRejected, 'start pose'):
            self.infer(eng)

    def test_unavailable_passes_fast_then_recovers(self):
        down = [True]

        def call(req, timeout=1.0):
            if down[0]:
                raise McuError('no reply')
            return self.mcu.call(req)
        real, eng = self.attach(call)
        out, tm = self.infer(eng)
        self.assertIs(out, real.out)
        self.assertNotIn('stm32_ms', tm)
        self.assertFalse(real.status_dict()['stm32']['available'])
        down[0] = False
        eng._gate.retry_at = 0
        self.assertIn('stm32_ms', self.infer(eng)[1])

    def test_unavailable_block_and_warn_modes(self):
        def dead(req, timeout=1.0):
            raise McuError('no reply')
        _, eng = self.attach(dead, if_unavailable='block')
        with self.assertRaisesRegex(G.ChunkRejected, 'unavailable'):
            self.infer(eng)
        real, eng = self.attach(self.mcu.call, if_rejected='warn')
        real.out = jump()
        self.assertIs(self.infer(eng)[0], real.out)
        self.assertEqual(real.status_dict()['stm32']['last_reject'], 'STEP_TOO_LARGE')


if __name__ == '__main__':
    unittest.main()
