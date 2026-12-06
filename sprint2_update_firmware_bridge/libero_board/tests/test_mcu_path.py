"""Đường lệnh qua STM32 (v1.1) với MCU giả = lõi firmware C++ thật (fw/host/build/libfranka_mcu.so).

Cần build trước: bash fw/host/build.sh (run_wsl.sh test tự làm việc này).
"""
import math
import re
import sys
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import contract as C  # noqa: E402
import mcu_link as M  # noqa: E402
from fake_backend import FakeBackend  # noqa: E402
from runner import BoardLink, WigglePolicy  # noqa: E402
from server import BoardServer  # noqa: E402
from sim_core import Simulation  # noqa: E402

TOKEN = 'test-token-0123456789'
HAVE_LIB = M.LIB_PATH.exists()


@unittest.skipUnless(HAVE_LIB, 'build fw/host first: bash fw/host/build.sh')
class FirmwareMatchesContract(unittest.TestCase):
    def setUp(self):
        self.mcu = M.FakeMcu()

    def tearDown(self):
        self.mcu.close()

    def test_limits_and_constants(self):
        L = C.DEFAULT_LIMITS
        um = lambda v: [int(round(x * 1e6)) for x in v]
        expect = (um(L['workspace_min_m']) + um(L['workspace_max_m'])
                  + um([L['max_reach_m'], L['max_step_pos_m'], L['max_step_rot_rad'],
                        L['max_first_pos_m'], L['max_first_rot_rad'], math.pi + 1e-3]) + [1000])
        self.assertEqual(self.mcu.limits(), expect)
        proto, fw, max_points, queue, per_part, outbox, period, hb = self.mcu.constants()
        self.assertEqual((proto, max_points, period, hb), (M.PROTOCOL_VERSION, C.MAX_POINTS, 1000 // C.CONTROL_HZ, 2000))
        self.assertEqual(per_part, M.MAX_POINTS_PER_PART)
        self.assertEqual(queue, 2)

    def test_reject_code_numbers_match(self):
        header = (ROOT / 'fw' / 'sketch' / 'franka_mcu.h').read_text(encoding='utf8')
        enum = header.split('enum Code')[1].split('};')[0]
        codes = {name: int(num) for name, num in re.findall(r'(\w+)\s*=\s*(\d+)', enum)}
        codes.pop('OK')
        for name, num in codes.items():
            self.assertEqual(C.REJECT_CODES[name], num, name)

    def test_crc_matches(self):
        wire = M.to_wire(np.random.default_rng(1).uniform(-0.5, 0.5, size=(30, 7)))
        self.assertEqual(self.mcu.crc32(wire), M.crc32_points(wire) & 0xFFFFFFFF)


class SetpointServerTest(unittest.TestCase):
    """Lớp chặn thứ hai: server tự kiểm tra lại từng SETPOINT."""

    def setUp(self):
        self.sim = Simulation(FakeBackend())

    def pose(self):
        s = self.sim.snapshot()['pose']
        return s['eef_pos'] + s['eef_axis_angle']

    def sp(self, seq, index, dz=0.0, last=False, **kw):
        p = self.pose()
        p[2] += dz
        msg = {'type': 'SETPOINT', 'contract': C.CONTRACT, 'run_id': self.sim.run_id, 'session_id': self.sid,
               'sequence_id': seq, 'index': index, 'last': last, 'point': p + [-1.0], 'mcu_ms': 0}
        if index == 0:
            msg['obs_id'] = self.sim.snapshot()['obs_id']
        msg.update(kw)
        return msg

    def test_wrong_path_both_ways(self):
        self.sid = self.sim.open_session('t', path='direct')
        self.assertEqual(self.sim.command(self.sp(0, 0), self.sid)['code'], 'WRONG_PATH')
        self.sim.close_session(self.sid)
        self.sid = self.sim.open_session('t', path='mcu', mcu='emulated')
        chunk = {'type': 'ACTION_CHUNK', 'contract': C.CONTRACT, 'run_id': self.sim.run_id, 'session_id': self.sid,
                 'sequence_id': 0, 'obs_id': 0, 'points': [self.pose() + [-1.0]]}
        self.assertEqual(self.sim.command(chunk, self.sid)['code'], 'WRONG_PATH')
        self.assertEqual((self.sim.snapshot()['path'], self.sim.snapshot()['mcu']), ('mcu', 'emulated'))
        self.assertFalse(self.sim.snapshot()['mcu_execution_verified'])

    def test_order_step_and_completion(self):
        self.sid = self.sim.open_session('t', path='mcu')
        self.assertEqual(self.sim.command(self.sp(0, 0), self.sid)['type'], 'ACK')
        self.assertEqual(self.sim.command(self.sp(0, 2), self.sid)['code'], 'STALE_SEQUENCE')   # bỏ qua index 1
        self.assertEqual(self.sim.command(self.sp(0, 1, dz=0.2), self.sid)['code'], 'STEP_TOO_LARGE')
        self.assertEqual(self.sim.command(self.sp(0, 1, last=True), self.sid)['type'], 'ACK')
        self.assertEqual(self.sim.command(self.sp(1, 1), self.sid)['code'], 'STALE_SEQUENCE')   # seq mới phải từ 0
        self.assertEqual(self.sim.command(self.sp(1, 0, obs_id=10**9), self.sid)['code'], 'STALE_OBSERVATION')
        self.assertEqual(sum(self.sim.tick() for _ in range(5)), 2)
        s = self.sim.snapshot()
        self.assertEqual((s['completed_sequence'], s['step'], s['metrics']['setpoints_accepted']), (0, 2, 2))

    def test_stream_capacity(self):
        self.sid = self.sim.open_session('t', path='mcu')
        self.assertEqual(C.STREAM_CAPACITY, 2 * C.MAX_POINTS)         # đủ cho 2 chunk đầy (bộ đệm đôi)
        for seq in range(2):
            for i in range(C.MAX_POINTS):
                last = i == C.MAX_POINTS - 1
                self.assertEqual(self.sim.command(self.sp(seq, i, last=last), self.sid)['type'], 'ACK')
        self.assertEqual(self.sim.command(self.sp(2, 0), self.sid)['code'], 'QUEUE_FULL')
        self.assertEqual(self.sim.snapshot()['metrics']['max_stream_points'], C.STREAM_CAPACITY)


@unittest.skipUnless(HAVE_LIB, 'build fw/host first: bash fw/host/build.sh')
class McuPathE2E(unittest.TestCase):
    """runner -> gateway -> MCU giả (firmware thật) -> SETPOINT -> server, qua socket thật."""

    def setUp(self):
        self.sim = Simulation(FakeBackend(), heartbeat_timeout_s=2.0)
        self.server = BoardServer(self.sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=False).start()
        http, tcp = self.server.ports
        self.mcu = M.FakeMcu()
        self.link = BoardLink('127.0.0.1', tcp, http, TOKEN, client='test', path='mcu', mcu='emulated')
        self.gw = M.McuGateway(self.link, self.mcu.call)
        obs = self.link.observation('jpeg')
        self.gw.open(obs['robot_state']['base_pos'], M.pose6(obs['robot_state']))

    def tearDown(self):
        self.gw.stop_pump()
        self.mcu.close()
        self.link.close()
        self.server.shutdown()

    def wait(self, cond, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.sim.snapshot()
            if cond(s):
                return s
            time.sleep(0.01)
        return self.sim.snapshot()

    def submit(self, points):
        obs = self.link.observation('jpeg')
        self.gw.feedback(M.pose6(obs['robot_state']))
        self.link.sequence += 1
        return self.gw.submit(points, self.link.sequence, obs['obs_id'])

    def test_chunks_flow_through_firmware_at_20hz(self):
        self.gw.probe()                      # như main.py trên board: PROBE trước, firmware hiện trên dashboard
        policy = WigglePolicy(n=10)
        t0 = time.monotonic()
        for k in range(3):
            obs = self.link.observation('jpeg')
            code, info = self.submit(policy(obs))
            self.assertEqual(code, 'OK')
            self.assertEqual((info['parts'], info['rpc_calls']), (3, 5))   # 10 điểm = 4+4+2
            s = self.wait(lambda s, k=k: s['completed_sequence'] >= k)
        elapsed = time.monotonic() - t0
        self.assertEqual((s['completed_sequence'], s['step'], s['path']), (2, 30, 'mcu'))
        self.assertEqual(s['metrics']['setpoints_accepted'], 30)
        self.assertEqual(self.gw.forwarded, 30)
        self.assertIsNone(self.gw.error)
        self.assertGreater(elapsed, 30 * 0.05 * 0.9)                      # MCU giữ nhịp 20 Hz, không phát dồn
        # bảng STM32 trên dashboard: nhịp đo bằng đồng hồ của firmware, trạng thái do gateway báo
        panel = self.sim.snapshot()['stm32']
        self.assertEqual((panel['path'], panel['source'], panel['setpoints']), ('mcu', 'emulated', 30))
        self.assertEqual(panel['schedule_ms'], 50)                        # lịch trong firmware, không phải số đo
        self.assertEqual(panel['timing']['n'], 27)                        # 3 chunk x 9 khoảng, không tính khe giữa chunk
        self.assertAlmostEqual(panel['timing']['median_ms'], 50, delta=5) # đo lúc lệnh tới server
        self.assertGreater(len(set(panel['timing']['recent_ms'])), 1)     # số đo thật có dao động
        self.assertEqual((panel['status']['firmware'], panel['status']['chunks_ok']), (10100, 3))
        self.assertTrue(panel['events'][0]['event'].startswith('CHUNK 2: STM32 accepted'))
        # điểm sim đã chạy = điểm runner gửi (sai số lượng tử hoá µm)
        np.testing.assert_allclose(self.sim.backend.backend.actions[-1][:3], policy(obs)[-1][:3], atol=0.03)

    def test_bad_chunk_stopped_at_mcu_never_reaches_sim(self):
        obs = self.link.observation('jpeg')
        pts = WigglePolicy(n=8)(obs)
        pts[4, 0] += 0.3
        code, _ = self.submit(pts)
        self.assertEqual(code, 'STEP_TOO_LARGE')
        time.sleep(0.3)
        s = self.sim.snapshot()
        self.assertEqual((s['step'], s['metrics']['setpoints_accepted'], s['status']), (0, 0, 'READY'))
        st = s['stm32']['status']
        self.assertEqual((st['last_reject'], st['chunks_rejected']), ('STEP_TOO_LARGE', 1))
        self.assertIn('REJECTED STEP_TOO_LARGE', s['stm32']['events'][0]['event'])

    def test_mcu_freeze_aborts_simulation(self):
        obs = self.link.observation('jpeg')
        self.assertEqual(self.submit(WigglePolicy(n=30)(obs))[0], 'OK')
        self.wait(lambda s: s['step'] >= 3)
        self.mcu.frozen = True                                             # MCU treo giữa chunk
        s = self.wait(lambda s: s['hold_latched'], timeout=4)
        self.assertEqual((s['hold_reason'], s['status']), ('ABORT', 'ABORTED'))
        self.assertIn('MCU did not reply', self.gw.error)
        step = s['step']
        time.sleep(0.3)
        self.assertEqual(self.sim.snapshot()['step'], step)
        self.assertLess(step, 30)

    def test_gateway_stall_makes_mcu_hold(self):
        obs = self.link.observation('jpeg')
        self.assertEqual(self.submit(WigglePolicy(n=30)(obs))[0], 'OK')
        self.wait(lambda s: s['step'] >= 3)
        self.gw.stop_pump()                                                # IQ8 ngừng kéo hộp thư
        time.sleep(0.6)
        self.assertEqual(self.gw.probe()['state'], 'HOLD')
        self.gw.rpc('HEARTBEAT')
        self.assertEqual(self.gw.mcu_hold_reason, 'OUTBOX_OVERFLOW')
        self.assertEqual(self.submit(WigglePolicy(n=5)(obs))[0], 'HOLD_LATCHED')

    def test_sim_rejection_aborts_mcu(self):
        self.sim.limits['max_step_pos_m'] = 0.0005                         # siết lớp chặn phía sim
        obs = self.link.observation('jpeg')
        pts = WigglePolicy(n=30)(obs)
        pts[10:, 2] += np.linspace(0, 0.04, 20)                            # vẫn hợp lệ với firmware
        self.assertEqual(self.submit(pts)[0], 'OK')
        self.wait(lambda s: s['metrics']['rejected'] > 0, timeout=4)
        end = time.monotonic() + 2
        while self.gw.error is None and time.monotonic() < end:
            time.sleep(0.01)
        self.assertIn('STEP_TOO_LARGE', self.gw.error or '')
        time.sleep(0.2)
        self.assertEqual(self.gw.probe()['state'], 'HOLD')                 # gateway đã ABORT MCU


@unittest.skipUnless(HAVE_LIB, 'build fw/host first: bash fw/host/build.sh')
class SlowPhysicsRegression(unittest.TestCase):
    """Hồi quy lỗi trên board 26/11: LIBERO ~45 ms/bước. Server từng giữ khoá trong lúc bước nên mỗi SETPOINT phải
    đợi; đường MCU chỉ chuyển ~11 điểm/s và STM32 HOLD vì OUTBOX_OVERFLOW sau 10 bước."""

    def setUp(self):
        self.sim = Simulation(FakeBackend(step_delay_s=0.045), heartbeat_timeout_s=2.0)
        self.server = BoardServer(self.sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=True).start()
        self.http, self.tcp = self.server.ports

    def tearDown(self):
        self.server.shutdown()

    def test_commands_not_blocked_by_physics_step(self):
        link = BoardLink('127.0.0.1', self.tcp, self.http, TOKEN, client='t')
        try:
            obs = link.observation('jpeg')
            self.assertEqual(link.send_chunk(WigglePolicy(n=30)(obs), obs['obs_id'])['type'], 'ACK')
            time.sleep(0.2)                       # vật lý đang bước liên tục
            worst = 0.0
            for _ in range(20):
                t = time.monotonic()
                link.state()
                worst = max(worst, time.monotonic() - t)
            self.assertLess(worst, 0.03, f'GET_STATE waited {worst * 1000:.0f} ms behind a physics step')
        finally:
            link.close()

    def test_mcu_path_keeps_20hz_with_slow_physics(self):
        mcu = M.FakeMcu()
        link = BoardLink('127.0.0.1', self.tcp, self.http, TOKEN, client='t', path='mcu', mcu='emulated')
        gw = M.McuGateway(link, mcu.call)
        try:
            obs = link.observation('jpeg')
            gw.open(obs['robot_state']['base_pos'], M.pose6(obs['robot_state']))
            pol = WigglePolicy(n=30)
            for k in range(2):
                obs = link.observation('jpeg')
                gw.feedback(M.pose6(obs['robot_state']))
                link.sequence += 1
                self.assertEqual(gw.submit(pol(obs), link.sequence, obs['obs_id'])[0], 'OK')
                end = time.monotonic() + 5
                while self.sim.snapshot()['completed_sequence'] < k and time.monotonic() < end and not gw.error:
                    time.sleep(0.02)
            self.assertIsNone(gw.error)
            self.assertEqual((self.sim.snapshot()['step'], gw.forwarded), (60, 60))
            self.assertLess(gw.forward_stats()['max_queue'], 6)
        finally:
            gw.stop_pump()
            mcu.close()
            link.close()


if __name__ == '__main__':
    unittest.main()
