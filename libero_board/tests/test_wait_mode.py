"""Chế độ chờ lệnh: Backend reset/start/stop qua HTTP, runner (--wait) chỉ chạy khi được Start."""
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fake_backend import FakeBackend  # noqa: E402
from runner import BoardLink, WigglePolicy, serve  # noqa: E402
from server import BoardServer  # noqa: E402
from sim_core import Simulation  # noqa: E402

TOKEN = 'board-token-0123456789'
OP = 'operator-token-0123456789'


class SlowResetBackend(FakeBackend):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.reset_delay = 0.0

    def reset(self, *a):
        time.sleep(self.reset_delay)
        return super().reset(*a)


class WaitModeTest(unittest.TestCase):
    def setUp(self):
        self.backend = SlowResetBackend(success_at_step=None, step_delay_s=0.002)
        self.sim = Simulation(self.backend)
        self.server = BoardServer(self.sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=False,
                                  operator_token=OP).start()
        self.http, self.tcp = self.server.ports
        self.stop = threading.Event()
        self.episodes = []

    def tearDown(self):
        self.stop.set()
        if hasattr(self, 'thread'):
            self.thread.join(timeout=5)
        if hasattr(self, 'link'):
            self.link.close()
        self.server.shutdown()

    def post(self, action, body=None, timeout=10):
        req = urllib.request.Request(f'http://127.0.0.1:{self.http}/api/operator/{action}',
                                     data=json.dumps(body or {}).encode(), method='POST',
                                     headers={'Authorization': f'Bearer {OP}'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            return json.load(e)

    def state(self):
        with urllib.request.urlopen(f'http://127.0.0.1:{self.http}/api/state', timeout=5) as r:
            return json.load(r)

    def until(self, cond, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.state()
            if cond(s):
                return s
            time.sleep(0.02)
        self.fail(f'timeout; last state {s["status"]} hold={s["hold_reason"]} armed={s["armed"]}')

    def start_runner(self, cycles=3):
        self.link = BoardLink('127.0.0.1', self.tcp, self.http, TOKEN, client='wait-test')
        args = SimpleNamespace(no_reset=True, cycles=cycles, execute=30, encoding='jpeg', policy='wiggle',
                               path='direct', suite=None, task_id=0, init_state=0, seed=1000)
        self.thread = threading.Thread(target=serve, args=(self.link, WigglePolicy, args),
                                       kwargs={'on_episode': self.episodes.append, 'stop': self.stop, 'poll_s': 0.02},
                                       daemon=True)
        self.thread.start()

    def test_runner_waits_for_start_then_runs_once_per_run(self):
        self.start_runner(cycles=2)
        s = self.until(lambda s: s['session_active'])
        self.assertEqual((s['status'], s['armed']), ('READY', False))      # Q4: đã nối trước khi reset
        time.sleep(0.3)
        self.assertEqual(self.state()['step'], 0)                           # chưa Start -> không chạy
        r = self.post('reset', {'suite': 'libero_goal', 'task_id': 3})
        self.assertTrue(r['ok'])
        time.sleep(0.2)
        self.assertEqual(self.state()['step'], 0)
        r = self.post('start')
        self.assertEqual((r['ok'], r['armed']), (True, True))
        self.until(lambda s: len(self.episodes) == 1)
        self.assertEqual(self.episodes[0]['final']['step'], 60)
        self.assertEqual(self.episodes[0]['task']['task_id'], 3)
        time.sleep(0.3)                                                     # không chạy lại lượt cũ
        self.assertEqual(self.state()['step'], 60)
        self.post('reset')                                                  # lượt mới: chờ Start lần nữa
        self.post('start')
        self.until(lambda s: len(self.episodes) == 2)

    def test_stop_mid_episode_returns_runner_to_waiting(self):
        self.start_runner(cycles=20)
        self.until(lambda s: s['session_active'])
        self.post('start')
        self.until(lambda s: s['step'] >= 10)
        r = self.post('stop')
        self.assertEqual((r['hold_reason'], r['status'], r['armed']), ('OPERATOR_STOP', 'ABORTED', False))
        self.until(lambda s: len(self.episodes) == 1)
        self.assertEqual(self.episodes[0]['final']['status'], 'ABORTED')
        self.post('reset')
        self.post('start')
        self.until(lambda s: s['status'] == 'RUNNING')

    def test_start_rules(self):
        self.post('stop')
        r = self.post('start')
        self.assertEqual((r['ok'], r['code']), (False, 'HOLD_LATCHED'))
        self.post('resume')
        self.assertTrue(self.post('start')['ok'])
        self.assertEqual(self.state()['armed'], True)
        self.post('reset')
        self.assertEqual(self.state()['armed'], False)                     # reset xoá Start cũ

    def test_resetting_state_and_stop_during_reset(self):
        self.backend.reset_delay = 1.0
        t = threading.Thread(target=self.post, args=('reset', {'task_id': 5}), daemon=True)
        t.start()
        s = self.until(lambda s: s['status'] == 'RESETTING', timeout=2)
        t0 = time.monotonic()
        r = self.post('stop')                                               # Q5: trả lời ngay, không chờ
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(r['ok'])
        self.assertEqual(self.post('start')['code'], 'RESETTING')
        t.join(timeout=5)
        s = self.state()
        self.assertEqual((s['status'], s['hold_latched'], s['hold_reason'], s['task']['task_id']),
                         ('READY', True, 'OPERATOR_STOP', 5))

    def test_state_has_joint_pos(self):
        s = self.state()
        self.assertEqual(len(s['pose']['joint_pos']), 7)
        self.assertEqual(len(s['pose']['gripper_qpos']), 2)
        self.assertEqual(len(s['base_pos']), 3)


if __name__ == '__main__':
    unittest.main()
