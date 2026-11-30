"""Server + runner qua socket thật (TCP + HTTP), backend giả. Mô phỏng: chạy bình thường, rút cáp, token sai."""
import json
import socket
import sys
import time
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import contract as C  # noqa: E402
from fake_backend import FakeBackend  # noqa: E402
from runner import BoardLink, HoldPolicy, LinkError, WigglePolicy  # noqa: E402
from server import BoardServer  # noqa: E402
from sim_core import Simulation  # noqa: E402

TOKEN = 'test-token-0123456789'


class E2ETest(unittest.TestCase):
    def setUp(self):
        self.sim = Simulation(FakeBackend(), heartbeat_timeout_s=1.0)
        self.server = BoardServer(self.sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=False).start()
        self.http_port, self.tcp_port = self.server.ports

    def tearDown(self):
        self.server.shutdown()

    def link(self, token=TOKEN):
        return BoardLink('127.0.0.1', self.tcp_port, self.http_port, token, client='test')

    def test_wiggle_cycles_and_observation(self):
        link = self.link()
        try:
            link.reset('libero_object', 2)
            policy = WigglePolicy(n=30)
            for _ in range(3):
                obs = link.observation('png')
                self.assertEqual(obs['images']['agentview'].shape, (32, 32, 3))
                self.assertEqual(obs['run_id'], link.run_id)
                reply = link.send_chunk(policy(obs), obs['obs_id'])
                self.assertEqual(reply['type'], 'ACK', reply)
                state = link.wait_done(link.sequence, timeout_s=10)
            self.assertEqual((state['completed_sequence'], state['step'], state['status']), (2, 90, 'RUNNING'))
            self.assertEqual(state['task']['task_id'], 2)
        finally:
            link.close()

    def test_bad_token_and_second_client(self):
        with self.assertRaises(LinkError):
            self.link('wrong-token-000000000')
        first = self.link()
        try:
            with self.assertRaises(LinkError) as cm:
                self.link()
            self.assertIn('BUSY', str(cm.exception))
        finally:
            first.close()

    def test_cable_pull_during_execution_holds(self):
        self.sim.limits['max_obs_age_s'] = 100
        link = self.link()
        obs = link.observation()
        link.send_chunk(HoldPolicy(60)(obs), obs['obs_id'])
        link.sock.shutdown(socket.SHUT_RDWR)                # "rút cáp"
        link.close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not self.sim.snapshot()['hold_latched']:
            time.sleep(0.01)
        s = self.sim.snapshot()
        self.assertEqual((s['hold_reason'], s['status']), ('CONNECTION_LOST', 'ABORTED'))
        step = s['step']
        time.sleep(0.2)
        self.assertEqual(self.sim.snapshot()['step'], step)  # không bước thêm sau HOLD
        self.assertLess(step, 60)

    def test_silent_runner_triggers_heartbeat_hold(self):
        # client tự viết, không gửi PING
        s = socket.create_connection(('127.0.0.1', self.tcp_port), timeout=3)
        f = s.makefile('rb')
        s.sendall((json.dumps({'type': 'HELLO', 'contract': C.CONTRACT, 'token': TOKEN}) + '\n').encode())
        w = json.loads(f.readline())
        obs_id = self.sim.snapshot()['obs_id']
        pos = self.sim.snapshot()['pose']
        pt = pos['eef_pos'] + pos['eef_axis_angle'] + [-1.0]
        msg = {'type': 'ACTION_CHUNK', 'contract': C.CONTRACT, 'run_id': w['run_id'], 'session_id': w['session_id'],
               'sequence_id': 0, 'obs_id': obs_id, 'points': [pt] * 64}
        self.server.stop.set()        # dừng vòng điều khiển để chunk chưa chạy xong khi watchdog kích hoạt
        s.sendall((json.dumps(msg) + '\n').encode())
        self.assertEqual(json.loads(f.readline())['type'], 'ACK')
        time.sleep(1.3)
        self.sim.tick()
        st = self.sim.snapshot()
        self.assertEqual((st['hold_reason'], st['status']), ('HEARTBEAT_TIMEOUT', 'ABORTED'))
        s.close()

    def test_http_has_no_write_access(self):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f'http://127.0.0.1:{self.http_port}/api/action', data=b'{}', method='POST')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 403)


if __name__ == '__main__':
    unittest.main()
