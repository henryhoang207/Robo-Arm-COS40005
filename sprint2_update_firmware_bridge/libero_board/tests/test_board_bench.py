"""Bộ đo board chạy ở chế độ --rehearsal (không cần board): kiểm tra script và báo cáo trước ngày có board."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'board_bench'))
import board_bench as B  # noqa: E402
import mcu_link as M  # noqa: E402


@unittest.skipUnless(M.LIB_PATH.exists(), 'build fw/host first: bash fw/host/build.sh')
class BoardBenchRehearsal(unittest.TestCase):
    def test_full_rehearsal_produces_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'bench'
            args = ['--rehearsal', '--out', str(out), '--board-python', sys.executable]
            self.assertEqual(B.main(['all', *args]), 0)
            bridge = json.loads((out / 'bridge.json').read_text())
            usb = json.loads((out / 'usb.json').read_text())
            fr = bridge['franka']
            self.assertEqual(bridge['size_sweep']['max_ok_ints'], 41)              # giới hạn giả lập của FakeBridge
            self.assertEqual((fr['open_code'], fr['reject_code_step'], fr['submit']['code']), (0, 13, 0))
            self.assertEqual(fr['submit']['rpc_calls'], 10)
            self.assertEqual((fr['stream']['points'], fr['stream']['in_order']), (30, True))
            self.assertEqual(fr['stream']['mcu_interval_ms']['min'], 50.0)
            self.assertEqual(fr['stream']['mcu_interval_ms']['max'], 50.0)
            self.assertEqual((fr['stall_test']['state'], fr['stall_test']['hold_reason']), (0, 4))
            self.assertEqual(usb['blobs']['250000']['ms']['n'], 5)
            summary = (out / 'SUMMARY.md').read_text()
            self.assertIn('REHEARSAL', summary)
            self.assertNotIn('**SAI**', summary)
            self.assertNotIn('**LỖI**', summary)
            self.assertTrue((out / 'inventory.txt').exists())

    def test_stage_uses_single_firmware_source(self):
        stage = B.stage_app()
        for name in ('franka_mcu.h', 'franka_mcu.cpp'):
            self.assertEqual((stage / 'sketch' / name).read_bytes(), (ROOT / 'fw' / 'sketch' / name).read_bytes())
        self.assertTrue((stage / 'sketch' / 'sketch.ino').exists())
        self.assertTrue((stage / 'python' / 'main.py').exists())
        self.assertTrue((stage / 'app.yaml').exists())


if __name__ == '__main__':
    unittest.main()
