"""Frozen baseline Relay thresholds; calibration never uses evaluation samples."""
import csv
import hashlib
import math
from pathlib import Path

from analyze import curve, performance, summary, metric_value, analysis_mode


def read_rows(folder):
    with (Path(folder) / 'measurements.csv').open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def values(rows, metric, mode, split):
    return [metric_value(r, metric) for r in rows
            if r['warmup'] == '0' and r['mode'] == mode and r['split'] == split
            and metric_value(r, metric) is not None]


def relay_threshold(samples, target):
    """Largest representable threshold meeting empirical >= target detection.

    Decision is strictly x > T. Move below the boundary value to handle ties;
    linear percentile interpolation can violate the target on small samples.
    """
    if not samples:
        return None
    allowed = math.floor((1 - target) * len(samples) + 1e-9)
    return math.nextafter(sorted(samples)[allowed], -math.inf)


def compare(baseline, condition):
    baseline, condition = Path(baseline), Path(condition)
    br, cr = read_rows(baseline), read_rows(condition)
    measured = [r for r in cr if r['warmup'] == '0' and r['mode'] == 'direct']
    evaluated = [r for r in measured if r['split'] == 'evaluation']
    result = dict(schema_version=2, baseline_sha256=hashlib.sha256(
        (baseline / 'measurements.csv').read_bytes()).hexdigest(), metrics={})
    mode = analysis_mode(condition)
    if mode != analysis_mode(baseline):
        raise ValueError('Baseline and condition analysis modes differ')
    result['one_way_analysis'] = mode
    metrics = ['one_way_ms', 'rtt_ms']
    if mode == 'uncorrected':
        metrics.insert(1, 'one_way_uncorrected_ms')
    for metric in metrics:
        cal = values(br, metric, 'relay', 'calibration')
        relay = values(br, metric, 'relay', 'evaluation')
        direct = values(cr, metric, 'direct', 'evaluation')
        base_direct = values(br, metric, 'direct', 'evaluation')
        operating = []
        for target in (.99, .98):
            threshold = relay_threshold(cal, target)
            if threshold is None:
                continue
            stats = performance(direct, relay, threshold)
            stats.update(target_detection=target,
                         calibration_detection=sum(v > threshold for v in cal) / len(cal),
                         observed_detection=1 - stats['far'] if stats['far'] is not None else None,
                         baseline_frr=performance(base_direct, relay, threshold)['frr'])
            operating.append(stats)
        result['metrics'][metric] = dict(calibration_n=len(cal),
            small_calibration=len(cal) < 1000, operating_points=operating,
            groups={name: dict(**summary(v), ecdf=curve(v)) for name, v in
                    [('direct', direct), ('relay', relay), ('baseline_direct', base_direct)]},
            blocks=[dict(block=b, **summary(values(
                [r for r in cr if int(r['block']) == b], metric, 'direct', 'evaluation')))
                for b in sorted({int(r['block']) for r in evaluated})])
    from clockcheck import summaries
    result['clock_checks'] = summaries(condition)
    result['baseline_clock_checks'] = summaries(baseline)
    result['counts'] = dict(attempted=len(measured), evaluation_attempted=len(evaluated),
        evaluation_errors=sum(r['status'] != 'ok' for r in evaluated),
        evaluation_failure_rate=(sum(r['status'] != 'ok' for r in evaluated) / len(evaluated)
                                 if evaluated else None),
        invalid_one_way=sum(r['status'] == 'ok' and r['one_way_valid'] != '1' for r in evaluated))
    result['counts']['uncorrected_negative'] = sum(v < 0 for v in values(cr, 'one_way_uncorrected_ms', 'direct', 'evaluation'))
    result['notes'] = [
        '미보정 편도는 성공한 유한 원시 값 전체를 사용하며, 음수와 품질 미통과 값도 포함합니다. 동기화 후 잔여 시계 차이를 제거하지 않았습니다.',
        '임계값은 기준 Relay의 기준 설정 회차에서만 결정하고 고정합니다.',
        '표와 ECDF는 평가 회차만 사용합니다. 실패는 분모에서 제외합니다. 편도 품질 미통과 값은 품질 필터 분석에서만 제외합니다.',
        '99%·98%는 기준 설정 표본의 목표입니다. 실제 평가 탐지율은 달라질 수 있습니다.',
        'FRR은 지연이 큰 값을 Relay로 보는 고정 규칙의 성능이며, 분포 전체의 중첩량은 아닙니다.',
        '시계 동기화 확인은 오차 0을 보장하지 않습니다. RTT는 편도 지연의 대체값이 아닙니다.']
    return result
