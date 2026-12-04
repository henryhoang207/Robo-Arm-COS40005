import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import contract as C  # noqa: E402
from fake_backend import FakeBackend  # noqa: E402
from sim_core import Simulation  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class SimTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.backend = FakeBackend()
        self.sim = Simulation(self.backend, clock=self.clock)
        self.sid = self.sim.open_session('test')

    def start(self):
        s = self.sim.snapshot()
        return np.array(s['pose']['eef_pos']), np.array(s['pose']['eef_axis_angle'])

    def msg(self, kind='ACTION_CHUNK', **kw):
        base = {'type': kind, 'contract': C.CONTRACT, 'run_id': self.sim.run_id, 'session_id': self.sid}
        return {**base, **kw}

    def chunk(self, seq, n=10, dz=0.0, obs_id=None, grip=-1.0):
        pos, rot = self.start()
        pts = [list(pos + [0, 0, dz * (i + 1)]) + list(rot) + [grip] for i in range(n)]
        return self.msg(sequence_id=seq, obs_id=self.sim.snapshot()['obs_id'] if obs_id is None else obs_id,
                        points=pts)

    def run_ticks(self, n):
        return sum(self.sim.tick() for _ in range(n))

    def test_chunk_executes_every_point_once(self):
        r = self.sim.command(self.chunk(0, n=10, dz=0.003), self.sid)
        self.assertEqual(r['type'], 'ACK', r)
        self.assertEqual(self.sim.status, 'RUNNING')
        self.assertEqual(self.run_ticks(15), 10)          # lockstep: dừng khi hết điểm
        s = self.sim.snapshot()
        self.assertEqual((s['completed_sequence'], s['step']), (0, 10))
        self.assertEqual(len(self.backend.actions), 10)
        np.testing.assert_allclose(self.backend.actions[-1][2] - self.backend.actions[0][2], 0.027, atol=1e-9)

    def test_realtime_mode_holds_between_chunks(self):
        sim = Simulation(FakeBackend(), mode='realtime', clock=self.clock)
        sid = sim.open_session('t')
        self.sid, self.sim = sid, sim
        self.assertEqual(self.run_ticks(5), 0)             # READY: chưa chạy
        sim.command(self.chunk(0, n=3), sid)
        self.assertEqual(self.run_ticks(8), 8)             # 3 điểm + 5 nhịp giữ tư thế
        self.assertEqual(sim.snapshot()['completed_sequence'], 0)

    def test_queue_is_double_buffer_and_all_or_nothing(self):
        self.assertEqual(self.sim.command(self.chunk(0), self.sid)['type'], 'ACK')
        self.assertEqual(self.sim.command(self.chunk(1), self.sid)['type'], 'ACK')
        r = self.sim.command(self.chunk(2), self.sid)
        self.assertEqual(r['code'], 'QUEUE_FULL')
        bad = self.chunk(2)
        bad['points'][5][0] += 1.0                         # 1 điểm xấu -> cả chunk bị từ chối
        self.run_ticks(10)
        r = self.sim.command(bad, self.sid)
        self.assertIn(r['code'], ('STEP_TOO_LARGE', 'OUT_OF_WORKSPACE'))
        self.assertEqual(self.sim.snapshot()['accepted_sequence'], 1)

    def test_context_and_sequence(self):
        self.assertEqual(self.sim.command({**self.chunk(0), 'run_id': 'old'}, self.sid)['code'], 'STALE_RUN')
        self.assertEqual(self.sim.command({**self.chunk(0), 'session_id': 'x'}, self.sid)['code'], 'STALE_SESSION')
        self.assertEqual(self.sim.command({**self.chunk(0), 'contract': 'v2'}, self.sid)['code'], 'BAD_CONTRACT')
        self.assertEqual(self.sim.command(self.chunk(0), 'other-session')['code'], 'STALE_SESSION')
        self.assertEqual(self.sim.command(self.chunk(0), self.sid)['type'], 'ACK')
        self.assertEqual(self.sim.command(self.chunk(0), self.sid)['code'], 'STALE_SEQUENCE')
        self.assertEqual(self.sim.command('junk', self.sid)['code'], 'BAD_MESSAGE')

    def test_stale_observation(self):
        old = self.sim.snapshot()['obs_id']
        self.sim.command(self.chunk(0, n=30), self.sid)
        self.run_ticks(30)
        r = self.sim.command(self.chunk(1, obs_id=10**6), self.sid)
        self.assertEqual(r['code'], 'STALE_OBSERVATION')
        self.sim.limits['max_obs_age_s'] = 1.0             # 30 bước = 1.5 s sim
        r = self.sim.command(self.chunk(1, obs_id=old), self.sid)
        self.assertEqual(r['code'], 'STALE_OBSERVATION')

    def test_heartbeat_timeout_latches_hold_and_aborts(self):
        self.sim.command(self.chunk(0, n=30), self.sid)
        self.run_ticks(5)
        self.clock.t += 2.5
        self.assertEqual(self.run_ticks(10), 0)            # không bước thêm sau HOLD
        s = self.sim.snapshot()
        self.assertTrue(s['hold_latched'])
        self.assertEqual((s['hold_reason'], s['status'], s['step']), ('HEARTBEAT_TIMEOUT', 'ABORTED', 5))
        self.clock.t += 0.1
        self.sim.heartbeat(self.sid)                       # heartbeat muộn không tự bỏ HOLD
        self.assertEqual(self.sim.command(self.chunk(1), self.sid)['code'], 'HOLD_LATCHED')
        self.sim.command(self.msg('RESUME'), self.sid)
        self.assertEqual(self.sim.command(self.chunk(1), self.sid)['code'], 'EPISODE_ENDED')

    def test_idle_session_without_motion_does_not_hold(self):
        self.clock.t += 10
        self.sim.tick()
        self.assertFalse(self.sim.hold_latched)

    def test_disconnect_and_reset(self):
        self.sim.command(self.chunk(0, n=30), self.sid)
        self.run_ticks(3)
        self.sim.close_session(self.sid)
        s = self.sim.snapshot()
        self.assertEqual((s['hold_reason'], s['status'], s['session_active']), ('CONNECTION_LOST', 'ABORTED', False))
        sid = self.sim.open_session('again')
        old_run = self.sim.run_id
        r = self.sim.command({'type': 'RESET', 'contract': C.CONTRACT, 'session_id': sid,
                              'suite': 'libero_goal', 'task_id': 3}, sid)
        self.assertEqual(r['type'], 'RESET_OK', r)
        self.assertNotEqual(self.sim.run_id, old_run)
        self.assertFalse(self.sim.hold_latched)
        self.assertEqual((self.sim.status, self.sim.task['suite'], self.sim.task['task_id']), ('READY', 'libero_goal', 3))
        self.assertEqual(self.backend.resets, 2)

    def test_second_session_is_busy(self):
        with self.assertRaises(C.ContractError) as cm:
            self.sim.open_session('intruder')
        self.assertEqual(cm.exception.code, 'BUSY')

    def test_abort_holds_immediately(self):
        self.sim.command(self.chunk(0, n=30), self.sid)
        self.run_ticks(4)
        self.sim.command(self.msg('ABORT'), self.sid)
        self.assertEqual(self.run_ticks(5), 0)
        self.assertEqual(self.sim.snapshot()['status'], 'ABORTED')

    def test_success_and_timeout_end_episode(self):
        sim = Simulation(FakeBackend(success_at_step=7), clock=self.clock)
        self.sim, self.sid = sim, sim.open_session('t')
        sim.command(self.chunk(0, n=20), self.sid)
        self.assertEqual(self.run_ticks(30), 7)
        self.assertEqual((sim.status, sim.end_reason), ('SUCCESS', 'TASK_SUCCESS'))
        self.assertEqual(sim.command(self.chunk(1), self.sid)['code'], 'EPISODE_ENDED')
        sim = Simulation(FakeBackend(max_steps=12), clock=self.clock)
        self.sim, self.sid = sim, sim.open_session('t')
        sim.command(self.chunk(0, n=20), self.sid)
        self.assertEqual(self.run_ticks(30), 12)
        self.assertEqual(sim.status, 'TIMEOUT')

    def test_backend_calls_stay_on_one_thread(self):
        # Hồi quy lỗi 23/11: RESET ở luồng TCP + step ở luồng điều khiển làm ảnh LIBERO bị sai.
        import threading
        seen = set()
        backend = FakeBackend()
        orig_reset, orig_step = backend.reset, backend.step
        backend.reset = lambda *a: (seen.add(threading.get_ident()), orig_reset(*a))[1]
        backend.step = lambda a: (seen.add(threading.get_ident()), orig_step(a))[1]
        sim = Simulation(backend, clock=self.clock)
        sid = sim.open_session('t')
        self.sim, self.sid = sim, sid
        t = threading.Thread(target=lambda: sim.command(
            {'type': 'RESET', 'contract': C.CONTRACT, 'session_id': sid, 'task_id': 1}, sid))
        t.start(); t.join()
        sim.command(self.chunk(0, n=3), sid)
        threading.Thread(target=lambda: self.run_ticks(3)).start()
        self.run_ticks(3)
        self.assertEqual(len(seen), 1)
        self.assertNotIn(threading.get_ident(), seen)

    def test_observation_matches_physics_step(self):
        self.sim.command(self.chunk(0, n=4, dz=0.01), self.sid)
        self.run_ticks(4)
        rec = self.sim.observation_record()
        self.assertEqual(rec['step'], 4)
        np.testing.assert_allclose(rec['robot_state']['eef_pos'], self.backend.pos)
        self.assertEqual(rec['_images']['agentview'][0, 0, 0], (4 * 7) % 255)


if __name__ == '__main__':
    unittest.main()
