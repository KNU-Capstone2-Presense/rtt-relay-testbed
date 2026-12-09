import csv
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from pathlib import Path

from analyze import analyze_run, percentile
from engine import Runner, validate
from protocol import recv_exact
from services import Server
from web import make_server


class TestProtocol(unittest.TestCase):
    def test_fragmented_stream(self):
        a,b=socket.socketpair()
        def write():
            for chunk in [b'a',b'bc',b'def']:
                a.sendall(chunk)
                time.sleep(.01)
            a.close()
        t=threading.Thread(target=write)
        t.start()
        with b:
            self.assertEqual(recv_exact(b,6,1),b'abcdef')
            with self.assertRaises(ConnectionError):
                recv_exact(b,1,1)
        t.join()

    def test_receive_deadline(self):
        a,b=socket.socketpair()
        with a,b:
            with self.assertRaises(TimeoutError):
                recv_exact(b,2,.02)

    def test_configuration_bounds(self):
        for bad in [{'size':1},{'blocks':2,'calibration_blocks':2},{'timeout':float('nan')},
                    {'require_sync':'false'},{'size':1048576,'count':1000}]:
            with self.assertRaises((ValueError,TypeError)):
                validate(bad)


class TestIntegration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.b=Server(('127.0.0.1',0),'receiver',output=self.root/'b')
        self.m=Server(('127.0.0.1',0),'relay',target=self.b.server_address,output=self.root/'m')
        for s in [self.b,self.m]:
            threading.Thread(target=s.serve_forever,daemon=True).start()

    def tearDown(self):
        for s in [self.m,self.b]:
            s.shutdown()
            s.server_close()
        self.temp.cleanup()

    def config(self,**kw):
        return dict(receiver_port=self.b.server_address[1],relay_port=self.m.server_address[1],
                    count=5,blocks=2,calibration_blocks=1,warmup=2,gap_ms=0,
                    block_pause_s=0,require_sync=False,**kw)

    def test_full_direct_relay_and_heldout_analysis(self):
        runner=Runner(self.root/'a')
        ident=runner.start(self.config())
        runner.thread.join(20)
        self.assertFalse(runner.thread.is_alive())
        self.assertEqual(runner.status()['status'],'completed',runner.status())
        folder=runner.root/ident
        with (folder/'measurements.csv').open() as f:
            rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),28)
        self.assertTrue(all(r['status']=='ok' for r in rows))
        self.assertTrue(all(int(r['tb_ns'])>0 for r in rows))
        self.assertTrue(all(float(r['relay_process_ms'])>=0 for r in rows if r['mode']=='relay'))
        result=analyze_run(folder)
        rtt=result['metrics']['rtt_ms']
        self.assertEqual(rtt['calibration_n'],5)
        self.assertEqual(rtt['evaluation']['direct_n'],5)
        self.assertEqual(rtt['evaluation']['relay_n'],5)
        self.assertEqual(result['attempted'],20)
        self.assertEqual(len(list(folder.glob('environment-*.json'))),4)

    def test_wrong_role_fails_explicitly(self):
        runner=Runner(self.root/'wrong')
        c=self.config()
        c.update(receiver_port=self.m.server_address[1],modes=['direct'])
        ident=runner.start(c)
        runner.thread.join(20)
        self.assertEqual(runner.status()['status'],'failed')
        self.assertIn('역할',runner.status()['error'])

    def test_unsynced_clock_blocks_main_measurement(self):
        runner=Runner(self.root/'clock')
        c=self.config()
        c.update(require_sync=True,modes=['direct'])
        with patch('engine.snapshot',return_value={'synced':False}):
            ident=runner.start(c)
            runner.thread.join(20)
        self.assertEqual(runner.status()['status'],'failed')
        self.assertIn('동기화',runner.status()['error'])
        result=analyze_run(runner.root/ident)
        self.assertEqual(result['attempted'],0)

    def test_synced_mock_enables_one_way_without_using_relay_record_for_decision(self):
        runner=Runner(self.root/'synced')
        c=self.config()
        c.update(require_sync=True)
        with patch('engine.snapshot',return_value={'synced':True,'clock_uncertainty_ms':0.01}), \
             patch('services.snapshot',return_value={'synced':True,'clock_uncertainty_ms':0.01}), \
             patch('monitor.snapshot',return_value={'synced':True,'clock_uncertainty_ms':0.01}):
            ident=runner.start(c)
            runner.thread.join(20)
        self.assertEqual(runner.status()['status'],'completed',runner.status())
        result=analyze_run(runner.root/ident)
        self.assertEqual(result['metrics']['one_way_ms']['groups']['direct']['n'],10)
        self.assertEqual(result['metrics']['one_way_ms']['groups']['relay']['n'],10)
        self.assertIsNotNone(result['metrics']['one_way_ms']['evaluation'])

    def test_cancel_and_single_run_lock(self):
        runner=Runner(self.root/'cancel')
        c=self.config()
        c.update(count=1000,gap_ms=10)
        ident=runner.start(c)
        with self.assertRaises(ValueError):
            runner.start(c)
        time.sleep(.15)
        runner.stop()
        runner.thread.join(20)
        self.assertEqual(runner.status()['status'],'cancelled')
        self.assertTrue((runner.root/ident/'measurements.csv').exists())


class TestAnalysis(unittest.TestCase):
    def test_no_evaluation_leakage(self):
        with tempfile.TemporaryDirectory() as root:
            with (Path(root)/'measurements.csv').open('w',newline='') as f:
                fields=['warmup','status','one_way_valid','mode','block','split','one_way_ms','rtt_ms']
                w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
                for mode,split,values,block in [('direct','calibration',[1,2,3],1),
                                               ('direct','evaluation',[2,4],2),('relay','evaluation',[2,5],2)]:
                    for v in values:
                        w.writerow(dict(warmup=0,status='ok',one_way_valid=1,mode=mode,
                                        block=block,split=split,one_way_ms=v,rtt_ms=v*2))
            result=analyze_run(root)['metrics']['one_way_ms']['evaluation']
            self.assertAlmostEqual(result['threshold_ms'],2.98)
            self.assertEqual(result['frr'],.5)
            self.assertEqual(result['far'],.5)


class TestWeb(unittest.TestCase):
    def test_local_access_and_cross_origin_block(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                make_server('0.0.0.0', 0, root)
            server=make_server('127.0.0.1',0,root)
            threading.Thread(target=server.serve_forever,daemon=True).start()
            url=f'http://127.0.0.1:{server.server_port}'
            try:
                with urllib.request.urlopen(url) as r:
                    page=r.read()
                    self.assertIn(b'Relay Latency Lab',page)
                    self.assertNotIn(b'id="token"',page)
                with urllib.request.urlopen(url+'/api/state') as r:
                    self.assertEqual(json.load(r)['status'],'idle')
                req=urllib.request.Request(url+'/api/stop',data=b'{}',headers={'Content-Type':'application/json','Origin':url})
                with urllib.request.urlopen(req) as r:
                    self.assertTrue(json.load(r)['ok'])
                for headers in [{'Host':'evil.example'}, {'Origin':'https://evil.example'}, {'Sec-Fetch-Site':'cross-site'}]:
                    req=urllib.request.Request(url+'/api/stop',data=b'{}',headers={'Content-Type':'application/json',**headers})
                    with self.assertRaises(urllib.error.HTTPError) as e:
                        urllib.request.urlopen(req)
                    self.assertEqual(e.exception.code,403)
                    e.exception.close()
            finally:
                server.shutdown();server.server_close()


if __name__=='__main__':
    unittest.main()
