"""API người vận hành (Backend Web Console): POST /api/operator/{reset,stop,resume,heartbeat}."""
import json
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fake_backend import FakeBackend  # noqa: E402
from runner import BoardLink, HoldPolicy  # noqa: E402
from server import BoardServer  # noqa: E402
from sim_core import Simulation  # noqa: E402

TOKEN = 'board-token-0123456789'
OP = 'operator-token-0123456789'


class OperatorApiTest(unittest.TestCase):
    def setUp(self):
        self.sim = Simulation(FakeBackend(), heartbeat_timeout_s=1.0)
        self.sim.operator_timeout_s = 0.5
        self.server = BoardServer(self.sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=True,
                                  operator_token=OP).start()
        self.http, self.tcp = self.server.ports

    def tearDown(self):
        self.server.shutdown()

    def post(self, action, body=None, token=OP, headers=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.http}/api/operator/{action}',
                                     data=json.dumps(body or {}).encode(), method='POST',
                                     headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json',
                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def state(self):
        with urllib.request.urlopen(f'http://127.0.0.1:{self.http}/api/state', timeout=5) as r:
            return json.load(r)

    def start_motion(self, n=60):
        link = BoardLink('127.0.0.1', self.tcp, self.http, TOKEN, client='test')
        obs = link.observation()
        self.assertEqual(link.send_chunk(HoldPolicy(n)(obs), obs['obs_id'])['type'], 'ACK')
        return link

    def test_auth(self):
        self.assertEqual(self.post('stop', token='wrong-token-0000000')[0], 401)
        self.assertEqual(self.post('stop', headers={'Origin': 'http://evil'})[0], 403)
        self.assertEqual(self.post('move')[0], 403)

    def test_reset_returns_new_run(self):
        old = self.state()['run_id']
        code, r = self.post('reset', {'suite': 'libero_goal', 'task_id': 4})
        self.assertEqual((code, r['ok'], r['status']), (200, True, 'READY'))
        self.assertNotEqual(r['run_id'], old)
        self.assertEqual(self.state()['task']['task_id'], 4)
        code, r = self.post('reset', {'suite': 'nope'})
        self.assertEqual((code, r['ok'], r['code']), (409, False, 'BAD_MESSAGE'))

    def test_stop_then_ready_flow(self):
        link = self.start_motion()
        try:
            time.sleep(0.2)
            code, r = self.post('stop')
            self.assertEqual((code, r['hold_latched'], r['hold_reason'], r['status']),
                             (200, True, 'OPERATOR_STOP', 'ABORTED'))
            step = self.state()['step']
            time.sleep(0.2)
            self.assertEqual(self.state()['step'], step)
            code, r = self.post('resume')                   # lượt đã ABORTED -> phải reset
            self.assertEqual((code, r['code']), (409, 'EPISODE_ENDED'))
            code, r = self.post('reset')
            self.assertEqual((r['status'], r['hold_latched']), ('READY', False))
        finally:
            link.close()

    def test_stop_while_ready_then_resume(self):
        code, r = self.post('stop')
        self.assertEqual((r['status'], r['hold_latched']), ('READY', True))
        code, r = self.post('resume')
        self.assertEqual((code, r['ok'], r['hold_latched'], r['status']), (200, True, False, 'READY'))

    def test_backend_lost_while_running_holds(self):
        self.assertTrue(self.post('heartbeat', {'watch': True})[1]['operator_watch'])
        link = self.start_motion(n=64)
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not self.state()['hold_latched']:
                time.sleep(0.05)
            s = self.state()
            self.assertEqual((s['hold_reason'], s['status']), ('OPERATOR_LOST', 'ABORTED'))
        finally:
            link.close()

    def test_backend_not_watching_does_not_hold(self):
        link = self.start_motion(n=20)
        try:
            time.sleep(1.3)
            self.assertFalse(self.state()['hold_latched'])
            self.post('heartbeat', {'watch': False})
            self.assertFalse(self.state()['operator']['watch'])
        finally:
            link.close()


if __name__ == '__main__':
    unittest.main()
