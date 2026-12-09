import json
import tempfile
import threading
import unittest
from pathlib import Path
from clockcheck import interval, probe, summaries
from engine import Runner
from services import Server


class ClockTests(unittest.TestCase):
    def test_asymmetric_interval_contains_offset(self):
        # Offset +500 ns, forward 100 ns, reverse 900 ns, residence 200 ns.
        r=interval(1000,1600,1800,2200,1200,200)
        self.assertTrue(r['valid'])
        self.assertLessEqual(r['offset_lower_ms'],.0005)
        self.assertGreaterEqual(r['offset_upper_ms'],.0005)
        self.assertNotEqual(r['midpoint_ms'],.0005)

    def test_clock_jump_and_impossible_interval(self):
        self.assertFalse(interval(0,10,20,500000,100,10)['valid'])
        self.assertFalse(interval(100,90,120,110,10,30)['valid'])

    def test_receiver_protocol_and_saved_run(self):
        with tempfile.TemporaryDirectory() as root:
            b=Server(('127.0.0.1',0),'receiver',output=Path(root)/'b')
            threading.Thread(target=b.serve_forever,daemon=True).start()
            try:
                r=probe(*b.server_address,threading.Event(),count=3)
                self.assertEqual(r['status'],'completed')
                self.assertEqual(len(r['samples']),3)
                runner=Runner(Path(root)/'a')
                ident=runner.start(dict(receiver_host='127.0.0.1',receiver_port=b.server_address[1],
                    modes=['direct'],blocks=1,calibration_blocks=0,count=2,warmup=0,
                    gap_ms=0,block_pause_s=0,require_sync=False))
                runner.thread.join(20)
                self.assertFalse(runner.thread.is_alive())
                self.assertEqual(runner.status()['status'],'completed',runner.status())
                checks=summaries(Path(root)/'a'/ident)
                self.assertEqual(len(checks),2)
                self.assertTrue(all(c['status']=='completed' for c in checks))
                # Real host scheduling/wall-clock precision can reject every probe.
                # Assert reporting integrity, not timing accuracy of the test machine.
                for path in (Path(root)/'a'/ident).glob('clock-check-*.json'):
                    raw=json.loads(path.read_text(encoding='utf-8'))
                    self.assertEqual(raw['valid_count'],sum(x['valid'] for x in raw['samples']))
                    self.assertEqual(raw['narrowest_exchange'] is None,raw['valid_count']==0)
                self.assertEqual({c['phase'] for c in checks},{'before','after'})
            finally:
                b.shutdown(); b.server_close()

    def test_failure_and_cancellation_are_explicit(self):
        cancel=threading.Event(); cancel.set()
        with tempfile.TemporaryDirectory() as root:
            b=Server(('127.0.0.1',0),'receiver',output=root)
            threading.Thread(target=b.serve_forever,daemon=True).start()
            try:
                r=probe(*b.server_address,cancel,count=3)
                self.assertEqual(r['status'],'cancelled')
                self.assertIsNone(r['narrowest_exchange'])
            finally:
                b.shutdown(); b.server_close()
            r=probe(*b.server_address,threading.Event(),count=3)
            self.assertEqual(r['status'],'failed')
            self.assertEqual(r['valid_count'],0)
