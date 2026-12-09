import unittest,tempfile,json,csv
from pathlib import Path
from analyze import analyze_run,metric_value
from comparison import compare
class UncorrectedTests(unittest.TestCase):
 def test_negative_quality_failed_included_but_errors_nonfinite_excluded(self):
  r=dict(status='ok',one_way_ms='-0.2',one_way_valid='0')
  self.assertEqual(metric_value(r,'one_way_uncorrected_ms'),-.2)
  self.assertIsNone(metric_value(r,'one_way_ms'))
  for value in ['nan','inf','']:
   self.assertIsNone(metric_value(dict(r,one_way_ms=value),'one_way_uncorrected_ms'))
  self.assertIsNone(metric_value(dict(r,status='error'),'one_way_uncorrected_ms'))
 def test_raw_and_filtered_analysis_separate(self):
  with tempfile.TemporaryDirectory() as t:
   p=Path(t);(p/'manifest.json').write_text(json.dumps({'config':{'one_way_analysis':'uncorrected'}}))
   rows=[]
   for split,block in [('calibration',1),('evaluation',2)]:
    for mode,value in [('direct',-.3),('relay',-.1)]:
     rows.append(dict(warmup=0,status='ok',mode=mode,split=split,block=block,one_way_ms=value,one_way_valid=0,rtt_ms=.5))
   with (p/'measurements.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
   a=analyze_run(p);c=compare(p,p)
   self.assertEqual(a['metrics']['one_way_uncorrected_ms']['groups']['direct']['n'],2)
   self.assertEqual(a['metrics']['one_way_ms']['groups']['direct']['n'],0)
   self.assertEqual(c['metrics']['one_way_uncorrected_ms']['operating_points'][0]['frr'],0)
   self.assertEqual(c['metrics']['one_way_uncorrected_ms']['operating_points'][0]['far'],0)
   self.assertEqual(c['counts']['uncorrected_negative'],1)
 def test_legacy_default(self):
  from engine import validate
  self.assertEqual(validate({})['one_way_analysis'],'quality_filtered')
  with self.assertRaises(ValueError):validate({'one_way_analysis':'bad'})
