import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import contract as C  # noqa: E402

BASE = np.array([-0.6, 0.0, 0.0])
START = BASE + np.array([0.45, -0.01, 0.26])
ROT = np.array([math.pi, 0.0, 0.0])


def chunk(n=5, **kw):
    pts = [list(START) + list(ROT) + [-1.0] for _ in range(n)]
    return {'sequence_id': 0, 'obs_id': 3, 'points': pts, **kw}


class GeometryTest(unittest.TestCase):
    def test_axis_angle_roundtrip(self):
        rng = np.random.default_rng(0)
        for _ in range(200):
            v = rng.normal(size=3)
            v = v / np.linalg.norm(v) * rng.uniform(0, math.pi - 1e-3)
            back = C.matrix_to_axis_angle(C.axis_angle_to_matrix(v))
            self.assertLess(C.rotation_distance(v, back), 1e-6)

    def test_rotation_distance_across_pi(self):
        # (pi,0,0) và (-pi,0,0) là cùng một hướng; vector khác nhau 2*pi nhưng góc thật là 0
        self.assertAlmostEqual(C.rotation_distance([math.pi, 0, 0], [-math.pi, 0, 0]), 0.0, places=6)
        self.assertAlmostEqual(C.rotation_distance([0, 0, 0], [0, 0, 0.3]), 0.3, places=6)


class ParseTest(unittest.TestCase):
    def test_valid(self):
        c = C.parse_chunk(chunk(), last_sequence=-1)
        self.assertEqual(c.points.shape, (5, 7))

    def expect(self, code, obj, last=-1):
        with self.assertRaises(C.ContractError) as cm:
            C.parse_chunk(obj, last_sequence=last)
        self.assertEqual(cm.exception.code, code)

    def test_rejections(self):
        self.expect('STALE_SEQUENCE', chunk(), last=0)
        self.expect('BAD_MESSAGE', chunk(sequence_id=-1))
        self.expect('BAD_MESSAGE', chunk(sequence_id=True))
        self.expect('BAD_MESSAGE', chunk(obs_id='3'))
        self.expect('BAD_LENGTH', chunk(n=0))
        self.expect('BAD_LENGTH', chunk(n=C.MAX_POINTS + 1))
        bad = chunk(); bad['points'][1] = bad['points'][1][:6]
        self.expect('BAD_LENGTH', bad)
        bad = chunk(); bad['points'][2][0] = 'x'
        self.expect('BAD_LENGTH', bad)
        bad = chunk(); bad['points'][2][0] = float('nan')
        self.expect('NOT_FINITE', bad)
        bad = chunk(); bad['points'][2][3] = 4.0
        self.expect('BAD_ROTATION', bad)
        bad = chunk(); bad['points'][2][6] = 1.5
        self.expect('BAD_GRIPPER', bad)


class MotionTest(unittest.TestCase):
    def check(self, pts, start=START):
        C.check_motion(np.asarray(pts, dtype=float), base_pos=BASE, start_pos=start, start_rot=ROT,
                       limits=C.DEFAULT_LIMITS)

    def expect(self, code, pts, start=START):
        with self.assertRaises(C.ContractError) as cm:
            self.check(pts, start)
        self.assertEqual(cm.exception.code, code)

    def line(self, step, n=10, axis=2):
        pts = []
        for i in range(n):
            p = START.copy(); p[axis] += step * i
            pts.append(list(p) + list(ROT) + [-1.0])
        return pts

    def test_ok(self):
        self.check(self.line(0.01))

    def test_workspace_is_base_relative(self):
        # cùng điểm nhưng gốc robot khác (scene libero_spatial z=0.912) -> phải ra ngoài
        pts = self.line(0.0)
        with self.assertRaises(C.ContractError) as cm:
            C.check_motion(np.asarray(pts), base_pos=BASE + [0, 0, 0.912], start_pos=START, start_rot=ROT,
                           limits=C.DEFAULT_LIMITS)
        self.assertEqual(cm.exception.code, 'OUT_OF_WORKSPACE')

    def test_step_and_first_jump(self):
        self.expect('STEP_TOO_LARGE', self.line(0.06))
        far = START + [0.2, 0, 0]
        self.expect('FIRST_JUMP_TOO_LARGE', self.line(0.0), start=far)
        rot_jump = self.line(0.0)
        rot_jump[3][3:6] = [2.6, 0.0, 0.0]            # quay 0.54 rad trong một nhịp
        self.expect('STEP_TOO_LARGE', rot_jump)

    def test_axis_angle_sign_flip_is_not_a_jump(self):
        pts = self.line(0.0)
        pts[4][3:6] = [-math.pi, 0.0, 0.0]
        self.check(pts)


if __name__ == '__main__':
    unittest.main()
