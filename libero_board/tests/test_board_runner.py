"""Runner IQ8 chạy thử trên laptop: main.py thật của app + host_relay.py thật (Unix socket) + firmware thật (MCU giả)
+ server thật. Chỉ thay `arduino.app_utils` (Bridge -> MCU giả) và engine NPU (chunk đi lên 1 mm/điểm)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'board_runner'))
import deploy_runner as D  # noqa: E402
import mcu_link as M  # noqa: E402
from fake_backend import FakeBackend  # noqa: E402
from server import BoardServer  # noqa: E402
from sim_core import Simulation  # noqa: E402

TOKEN = 'test-token-0123456789'

STUB_APP_UTILS = '''
import sys
sys.path.insert(0, %r)
from mcu_link import FakeMcu
_mcu = FakeMcu()
class _Bridge:
    def call(self, method, *params, timeout=1.0):
        assert method == 'franka_mcu_v1', method
        return _mcu.call(list(params[0]), timeout)
Bridge = _Bridge()
class App:
    @staticmethod
    def run(user_loop):
        user_loop(); user_loop()
'''

STUB_ENGINE = '''
import numpy as np
class XVLAOnboardEngine:
    def __init__(self, models_dir):
        self.init_ms = {'vision': 1.0, 'bart': 1.0, 'core': 1.0}
    def infer_chunk(self, v0, v1, text, eef_pos, eef_mat):
        assert v0.shape == (32, 32, 3) and v1.shape == (32, 32, 3) and text
        import contract as C
        rot = C.matrix_to_axis_angle(np.asarray(eef_mat, dtype=np.float64))
        pts = [list(eef_pos[:2]) + [float(eef_pos[2]) + 0.001 * (i + 1)] + list(rot) + [-1.0] for i in range(30)]
        return np.asarray(pts, dtype=np.float32), {'total_ms': 5.0, 'vision_2v_ms': 2.0, 'bart_ms': 1.0, 'core10_ms': 2.0}
'''


@unittest.skipUnless(M.LIB_PATH.exists(), 'build fw/host first: bash fw/host/build.sh')
class BoardRunnerOnLaptop(unittest.TestCase):
    def run_app(self, path):
        sim = Simulation(FakeBackend(), heartbeat_timeout_s=2.0)
        server = BoardServer(sim, TOKEN, web_port=0, tcp_port=0, realtime_pacing=True).start()
        http_port, tcp_port = server.ports
        tmp = Path(tempfile.mkdtemp(prefix='runner-'))   # đường dẫn ngắn: Unix socket giới hạn ~100 ký tự
        relay = None
        try:
            st = D.stage({'suite': 'libero_object', 'task_id': 0, 'cycles': 3, 'path': path, 'token': TOKEN})
            app = tmp / 'app'
            shutil.copytree(st, app)
            (app / 'python' / 'arduino').mkdir()
            (app / 'python' / 'arduino' / '__init__.py').write_text('')
            (app / 'python' / 'arduino' / 'app_utils.py').write_text(STUB_APP_UTILS % str(ROOT))
            (app / 'python' / 'xvla_npu_engine.py').write_text(STUB_ENGINE)
            relay = subprocess.Popen([sys.executable, '-u', str(ROOT / 'board_runner' / 'host_relay.py'),
                                      '--app-dir', str(app), '--control-port', str(tcp_port),
                                      '--obs-port', str(http_port)], stdout=subprocess.PIPE, text=True)
            self.assertIn('RELAY_READY', ''.join(relay.stdout.readline() for _ in range(3)))
            r = subprocess.run([sys.executable, '-u', 'main.py'], cwd=app / 'python', capture_output=True, text=True,
                               timeout=60, env={**os.environ, 'PYTHONPATH': ''})
            self.assertIn('RUN_DONE', r.stdout, r.stdout + r.stderr)
            run = json.loads(sorted((app / 'results').glob('run_*.json'))[-1].read_text())
            return run, sim.snapshot()
        finally:
            if relay is not None:
                relay.terminate()
                relay.wait(timeout=5)
                relay.stdout.close()
            server.shutdown()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_mcu_path_through_relay(self):
        run, s = self.run_app('mcu')
        cyc = [c for c in run['cycles'] if 'exec_ms' in c]
        self.assertEqual(len(cyc), 3)
        self.assertEqual((run['final']['status'], s['step'], s['path'], s['mcu']), ('RUNNING', 90, None, ''))
        self.assertEqual(run['mcu']['forwarded_setpoints'], 90)
        self.assertIsNone(run['mcu']['error'])
        self.assertEqual(cyc[0]['mcu_rpc_calls'], 10)
        self.assertEqual(cyc[0]['npu']['total_ms'], 5.0)
        self.assertGreater(cyc[0]['exec_ms'], 1300)          # firmware giữ nhịp 20 Hz: 30 điểm ≈ 1,5 s
        self.assertEqual(s['metrics']['setpoints_accepted'], 90)

    def test_direct_path_through_relay(self):
        run, s = self.run_app('direct')
        self.assertEqual((run['final']['status'], s['step'], s['metrics']['setpoints_accepted']), ('RUNNING', 90, 0))


if __name__ == '__main__':
    unittest.main()
