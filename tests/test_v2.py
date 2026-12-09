import csv
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from campaign import Campaign
from comparison import compare, relay_threshold
from engine import Runner
from network_condition import filters
from services import Server
from web import make_server


class ComparisonTests(unittest.TestCase):
    def write(self, folder, groups):
        folder.mkdir()
        with (folder/'measurements.csv').open('w',newline='') as f:
            w=csv.DictWriter(f,fieldnames=['mode','split','warmup','status','one_way_valid','one_way_ms','rtt_ms','block'])
            w.writeheader()
            for mode,split,vals in groups:
                for val in vals:
                    w.writerow(dict(mode=mode,split=split,warmup=0,status='ok',one_way_valid=1,
                        one_way_ms=val,rtt_ms=val*2,block=1 if split=='calibration' else 2))

    def test_target_handles_small_samples_and_ties(self):
        for samples in ([1]*100,[1,2,3],list(range(1000))):
            for target in (.98,.99):
                t=relay_threshold(samples,target)
                self.assertGreaterEqual(sum(v>t for v in samples)/len(samples),target)
        self.assertIsNone(relay_threshold([],.99))

    def test_frozen_relay_and_heldout_only(self):
        with tempfile.TemporaryDirectory() as root:
            b,c=Path(root)/'b',Path(root)/'c'
            self.write(b,[('relay','calibration',[10]*100),('relay','evaluation',[9,11]),
                          ('direct','evaluation',[1,2])])
            self.write(c,[('direct','calibration',[10000]),('direct','evaluation',[5,12])])
            r=compare(b,c)['metrics']['one_way_ms']
            self.assertEqual(r['groups']['direct']['mean'],8.5)
            self.assertEqual(r['operating_points'][0]['frr'],.5)
            self.assertEqual(r['operating_points'][0]['far'],.5)
            self.assertEqual(r['operating_points'][0]['baseline_frr'],0)
            self.assertLess(r['operating_points'][0]['threshold_ms'],10)

    def test_network_filter_excludes_management(self):
        commands=filters('ens5','192.0.2.10',[5000,5002])
        self.assertEqual(len(commands),2)
        self.assertIn('192.0.2.10/32',commands[0])
        self.assertIn('5000',commands[0])
        with self.assertRaises(ValueError): filters('ens5','192.0.2.10',[22])
        with self.assertRaises(ValueError): filters('ens5;rm','192.0.2.10',[5000])


class V2Integration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.b=Server(('127.0.0.1',0),'receiver',output=self.root/'b')
        self.m=Server(('127.0.0.1',0),'relay',target=self.b.server_address,output=self.root/'m')
        self.agent=make_server('127.0.0.1',0,self.root/'remote')
        for s in (self.b,self.m,self.agent):
            threading.Thread(target=s.serve_forever,daemon=True).start()
        self.cfg=dict(receiver_host='127.0.0.1',receiver_port=self.b.server_address[1],
            relay_port=self.m.server_address[1],count=3,warmup=0,blocks=2,
            calibration_blocks=1,gap_ms=0,block_pause_s=0,require_sync=False)

    def tearDown(self):
        for s in (self.agent,self.m,self.b):
            s.shutdown();s.server_close()
        self.temp.cleanup()

    def test_baseline_then_remote_direct_collection(self):
        self.cfg['one_way_analysis']='uncorrected'
        workers=self.root/'workers.json'
        workers.write_text(json.dumps({'A1':{'url':f'http://127.0.0.1:{self.agent.server_port}'}}))
        campaign=Campaign(Runner(self.root/'local'),workers)
        baseline=campaign.start(dict(worker='A0',kind='baseline',config=self.cfg,environment_confirmed=True))
        campaign.thread.join(15)
        self.assertFalse(campaign.thread.is_alive())
        self.assertEqual(campaign.list()[0]['status'],'completed',campaign.list())
        condition=campaign.start(dict(worker='A1',kind='condition',baseline=baseline,
            config=dict(self.cfg,modes=['direct']),environment_confirmed=True))
        campaign.thread.join(15)
        self.assertFalse(campaign.thread.is_alive())
        self.assertEqual(campaign.list()[0]['status'],'completed',campaign.list())
        result=json.loads((campaign.folder(condition)/'comparison.json').read_text(encoding='utf-8'))
        self.assertEqual(result['metrics']['rtt_ms']['groups']['direct']['n'],3)
        self.assertEqual(result['metrics']['rtt_ms']['calibration_n'],3)
        self.assertEqual(result['baseline_id'],baseline)
        self.assertEqual(result['metrics']['one_way_uncorrected_ms']['groups']['direct']['n'],3)
        self.assertEqual(result['metrics']['one_way_ms']['groups']['direct']['n'],0)
        with self.assertRaises(ValueError):
            campaign.start(dict(worker='A1',kind='condition',baseline=baseline,
                config=dict(self.cfg,modes=['direct'],one_way_analysis='quality_filtered'),environment_confirmed=True))
        with self.assertRaises(ValueError):
            campaign.start(dict(worker='A1',kind='condition',baseline=baseline,
                config=dict(self.cfg,modes=['direct'],size=2048),environment_confirmed=True))

    def test_transport_failure_is_not_replaced(self):
        import engine
        original=engine.recv_exact
        calls=[0]
        def fail_once(*args):
            calls[0]+=1
            if calls[0]==1:
                raise TimeoutError('injected loss timeout')
            return original(*args)
        runner=Runner(self.root/'retry')
        with patch('engine.recv_exact',side_effect=fail_once):
            ident=runner.start(dict(self.cfg,modes=['direct'],continue_on_error=True,timeout=1))
            runner.thread.join(25)
        self.assertFalse(runner.thread.is_alive())
        self.assertEqual(runner.status()['status'],'completed',runner.status())
        with (runner.root/ident/'measurements.csv').open() as f:
            rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),6)
        self.assertEqual(sum(r['status']=='error' for r in rows),1)
        self.assertEqual([int(r['sequence']) for r in rows if r['block']=='1'],[0,1,2])
        self.assertEqual(rows[1]['session'],'1')

    def test_synced_but_uncertain_clock_excluded(self):
        runner=Runner(self.root/'uncertain')
        snapshot={'synced':True,'clock_uncertainty_ms':2}
        with patch('engine.snapshot',return_value=snapshot),patch('services.snapshot',return_value=snapshot),patch('monitor.snapshot',return_value=snapshot):
            ident=runner.start(dict(self.cfg,require_sync=True,modes=['direct']))
            runner.thread.join(10)
        with (runner.root/ident/'measurements.csv').open() as f:
            rows=list(csv.DictReader(f))
        self.assertTrue(all(r['one_way_valid']=='0' for r in rows))
        self.assertTrue(all(float(r['clock_uncertainty_ms'])==4 for r in rows))


if __name__=='__main__':
    unittest.main()
