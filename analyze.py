"""Block-separated calibration/evaluation. No statistical independence claim."""
import argparse
import csv
import json
import math
import statistics
from pathlib import Path


def percentile(values, q):
    s = sorted(values)
    if not s:
        return None
    pos = (len(s)-1)*q
    low = int(pos)
    high = min(low+1,len(s)-1)
    return s[low] + (s[high]-s[low])*(pos-low)


def summary(values):
    return dict(n=len(values),mean=statistics.mean(values) if values else None,
                median=statistics.median(values) if values else None,
                sd=statistics.stdev(values) if len(values)>1 else None,
                p95=percentile(values,.95),p99=percentile(values,.99),
                min=min(values) if values else None,max=max(values) if values else None)


def curve(values):
    values = sorted(values)
    if not values:
        return []
    indices = sorted(set(round(i*(len(values)-1)/min(499,len(values)-1)) for i in range(min(500,len(values))))) if len(values)>1 else [0]
    return [[values[i],(i+1)/len(values)] for i in indices]


def performance(direct, relay, threshold):
    return dict(threshold_ms=threshold,direct_n=len(direct),relay_n=len(relay),
                frr=sum(x>threshold for x in direct)/len(direct) if direct else None,
                far=sum(x<=threshold for x in relay)/len(relay) if relay else None)


def metric_value(row, metric):
    if row.get('status') != 'ok':
        return None
    source = 'one_way_ms' if metric == 'one_way_uncorrected_ms' else metric
    if metric == 'one_way_ms' and row.get('one_way_valid') != '1':
        return None
    try:
        value = float(row[source])
        return value if math.isfinite(value) else None
    except (KeyError, ValueError, TypeError):
        return None


def analysis_mode(folder):
    path = Path(folder)/'manifest.json'
    return json.loads(path.read_text(encoding='utf-8')).get('config', {}).get(
        'one_way_analysis', 'quality_filtered') if path.exists() else 'quality_filtered'


def analyze_run(folder, fixed_threshold=None, threshold_metric='one_way_ms'):
    folder = Path(folder)
    with (folder/'measurements.csv').open(encoding='utf-8',newline='') as f:
        rows = list(csv.DictReader(f))
    measured = [r for r in rows if r['warmup']=='0']
    result = dict(attempted=len(measured),errors=sum(r['status']!='ok' for r in measured),
                  warmup_rows=len(rows)-len(measured),
                  invalid_one_way=sum(r['status']=='ok' and r['one_way_valid']!='1' for r in measured),metrics={})
    result['one_way_analysis'] = analysis_mode(folder)
    metrics = ['one_way_ms','rtt_ms']
    if result['one_way_analysis'] == 'uncorrected':
        metrics.insert(1, 'one_way_uncorrected_ms')
    for metric in metrics:
        good = [dict(r, **{metric: metric_value(r, metric)}) for r in measured
                if metric_value(r, metric) is not None]
        groups = {}
        for mode in ['direct','relay']:
            values = [float(r[metric]) for r in good if r['mode']==mode]
            groups[mode] = {**summary(values),'ecdf':curve(values)}
        blocks = []
        for block in sorted(set(int(r['block']) for r in measured)):
            for mode in ['direct','relay']:
                subset = [r for r in good if int(r['block'])==block and r['mode']==mode]
                if subset:
                    blocks.append(dict(block=block,mode=mode,split=subset[0]['split'],**summary([float(r[metric]) for r in subset])))
        cal = [float(r[metric]) for r in good if r['mode']=='direct' and r['split']=='calibration']
        d = [float(r[metric]) for r in good if r['mode']=='direct' and r['split']=='evaluation']
        r = [float(r[metric]) for r in good if r['mode']=='relay' and r['split']=='evaluation']
        external = fixed_threshold is not None and metric == threshold_metric
        threshold = fixed_threshold if external else percentile(cal,.99)
        evaluation = performance(d,r,threshold) if threshold is not None else None
        sweep = [performance(d,r,percentile(cal,q)) for q in [.5,.9,.95,.99,1.0]] if cal else []
        result['metrics'][metric] = dict(groups=groups,blocks=blocks,calibration_n=len(cal),
                                         threshold_source='external' if external else 'direct calibration p99',
                                         evaluation=evaluation,threshold_sweep=sweep)
    result['notes'] = ['편도 유효성 표시는 기본 품질 점검이며 동기화 오차가 0임을 보장하지 않습니다.',
                       '실패/취소/미시도는 별도 확인. FAR/FRR은 성공한 유효 평가 표본을 분모로 사용합니다.',
                       '반복 메시지는 독립적인 실험 환경 표본이 아닙니다. 블록별 결과도 확인하세요.']
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('folder')
    parser.add_argument('--threshold-ms',type=float,help='External threshold for the chosen metric only')
    parser.add_argument('--metric',choices=['one_way_ms','rtt_ms'],default='one_way_ms')
    args = parser.parse_args()
    if args.threshold_ms is not None and (not __import__('math').isfinite(args.threshold_ms) or args.threshold_ms < 0):
        parser.error('threshold must be finite and nonnegative')
    result = analyze_run(args.folder,args.threshold_ms,args.metric)
    destination = Path(args.folder)/('analysis-external.json' if args.threshold_ms is not None else 'analysis.json')
    destination.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(destination)
