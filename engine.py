import csv
import hashlib
import json
import math
import random
import threading
import time
import uuid
from pathlib import Path

from monitor import Monitor, snapshot
from protocol import ACK, HEADER, VERSION, connect, digest, frame, recv_exact, recv_json, send_json

DEFAULTS = dict(name='pilot', receiver_host='127.0.0.1', receiver_port=5000,
                relay_host='127.0.0.1', relay_port=5001, modes=['direct', 'relay'],
                size=1024, count=1000, blocks=10, calibration_blocks=5,
                warmup=50, gap_ms=100, block_pause_s=2, timeout=10,
                seed=42, order='balanced', nodelay=True, require_sync=True,
                load='idle', region_a='Seoul', region_b='Seoul', region_m='Seoul',
                instance_type='', notes='', continue_on_error=False,
                max_reconnects=10, max_clock_uncertainty_ms=1.0, clock_check=True, one_way_analysis="quality_filtered")
FIELDS = ['run_id', 'block', 'mode', 'split', 'sequence', 'warmup', 'status',
          'ta_ns', 'tb_ns', 'one_way_ms', 'rtt_ms', 'relay_process_ms',
          'clock_span_error_ms', 'clock_synced_at_start', 'clock_synced_block',
          'one_way_valid', 'error', 'session', 'clock_uncertainty_ms']


def validate(raw):
    if not isinstance(raw, dict):
        raise ValueError('configuration must be an object')
    c = {**DEFAULTS, **raw}
    for key, lo, hi in [('receiver_port',1,65535), ('relay_port',1,65535),
                        ('size',HEADER.size,1048576), ('count',1,10000),
                        ('blocks',1,100), ('calibration_blocks',0,99),
                        ('warmup',0,1000), ('seed',0,2147483647), ('max_reconnects',0,100)]:
        if isinstance(c[key], bool) or int(c[key]) != float(c[key]):
            raise ValueError(f'{key}: integer required')
        c[key] = int(c[key])
        if not lo <= c[key] <= hi:
            raise ValueError(f'{key}: {lo}..{hi}')
    if c['calibration_blocks'] >= c['blocks']:
        raise ValueError('기준 블록 수는 전체 회차보다 작아야 합니다.')
    for key, lo, hi in [('gap_ms',0,10000), ('block_pause_s',0,60), ('timeout',1,60),
                        ('max_clock_uncertainty_ms',0.001,1000)]:
        c[key] = float(c[key])
        if not math.isfinite(c[key]) or not lo <= c[key] <= hi:
            raise ValueError(f'invalid {key}')
    if c['modes'] not in (['direct'], ['relay'], ['direct','relay']):
        raise ValueError('invalid modes')
    if c['one_way_analysis'] not in ('quality_filtered', 'uncorrected'):
        raise ValueError('invalid one_way_analysis')
    if c['order'] not in ('balanced', 'random'):
        raise ValueError('invalid order')
    for key in ['nodelay', 'require_sync', 'continue_on_error', 'clock_check']:
        if not isinstance(c[key], bool):
            raise ValueError(f'{key}: boolean required')
    for key in ['name','receiver_host','relay_host','load','region_a','region_b','region_m','instance_type','notes']:
        if not isinstance(c[key], str) or len(c[key]) > 2000:
            raise ValueError(f'invalid {key}')
    if not c['receiver_host'].strip() or not c['relay_host'].strip():
        raise ValueError('host required')
    for key in ('receiver_host','relay_host'):
        c[key] = c[key].strip()
        if '/' in c[key] or any(ch.isspace() for ch in c[key]):
            raise ValueError('서버 주소에는 IP 또는 호스트 이름만 입력하세요: '+key)
    # A block is buffered in memory to keep disk I/O out of timing windows.
    if (c['count'] + c['warmup']) * c['size'] > 64 * 1024 * 1024:
        raise ValueError('블록당 사전 생성 메시지는 최대 64MiB입니다. 크기 또는 횟수를 줄이세요.')
    return c


def synced(meta):
    if not meta or 'error' in meta:
        return False
    ok = meta.get('environment', {}).get('synced', False)
    return ok and (synced(meta['downstream']) if meta.get('downstream') else True)


def report_synced(report):
    if not report or not report.get('samples'):
        return False
    return all(x.get('synced', False) for x in report['samples']) and (
        report_synced(report['downstream']) if report.get('downstream') else True)


def matching_code(meta, expected):
    return meta.get('code_sha256') == expected and (
        matching_code(meta['downstream'],expected) if meta.get('downstream') else True)


def code_hash():
    h = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob('*.py')):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()


class Runner:
    def __init__(self, root='results'):
        self.root = Path(root)
        self.root.mkdir(exist_ok=True, parents=True)
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.state = {'status': 'idle'}
        self.thread = None

    def update(self, **values):
        with self.lock:
            self.state.update(values)

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, raw):
        config = validate(raw)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError('이미 실험 중입니다. 동시에 한 실행만 가능합니다.')
            run_id = str(uuid.uuid4())
            self.cancel.clear()
            self.state = dict(status='running', run_id=run_id, block=0, mode='', completed=0,
                              total=config['blocks'] * len(config['modes']) * config['count'], error='')
            self.thread = threading.Thread(target=self._run, args=(run_id,config), daemon=True)
            self.thread.start()
        return run_id

    def stop(self):
        self.cancel.set()
        if self.status().get('status') == 'running':
            self.update(status='stopping')

    def _run(self, run_id, c):
        folder = self.root / run_id
        folder.mkdir()
        rng = random.Random(c['seed'])
        schedule = []
        for block in range(1, c['blocks']+1):
            modes = list(c['modes'])
            if c['order'] == 'random':
                rng.shuffle(modes)
            elif block % 2 == 0:
                modes.reverse()
            schedule.extend((block,m) for m in modes)
        manifest = dict(run_id=run_id, config=c, schedule=schedule, started_ns=time.time_ns(),
                        code_sha256=code_hash(), status='running', error='')
        self.save_manifest(folder, manifest)
        done = 0
        try:
            with (folder / 'measurements.csv').open('w',newline='',encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=FIELDS)
                writer.writeheader()
                f.flush()
                for block, mode in schedule:
                    if self.cancel.is_set():
                        break
                    self.update(block=block, mode=mode, phase='preparing')
                    self._clock_check(c, block, mode, folder, 'before')
                    if self.cancel.is_set():
                        break
                    rows, block_error = self._block(run_id, c, block, mode, folder)
                    writer.writerows(rows)
                    f.flush()
                    done += sum(not r['warmup'] for r in rows)
                    self.update(completed=done)
                    if not self.cancel.is_set():
                        self._clock_check(c, block, mode, folder, 'after')
                    if block_error:
                        raise RuntimeError(block_error)
                    self.cancel.wait(c['block_pause_s'])
            manifest['status'] = 'cancelled' if self.cancel.is_set() else 'completed'
        except Exception as exc:
            manifest.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        finally:
            manifest['finished_ns'] = time.time_ns()
            self.save_manifest(folder, manifest)
            try:
                from analyze import analyze_run
                result = analyze_run(folder)
                (folder / 'analysis.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            except Exception as exc:
                manifest['analysis_error'] = str(exc)
                self.save_manifest(folder,manifest)
            self.update(status=manifest['status'],error=manifest['error'],phase='finished')

    def _clock_check(self, c, block, mode, folder, phase):
        if not c['clock_check']:
            return
        from clockcheck import probe
        self.update(phase='clock_check_'+phase)
        # Let the preceding receiver handler release its session lock.
        if self.cancel.wait(.1):
            return
        data = probe(c['receiver_host'],c['receiver_port'],self.cancel)
        data.update(block=block,mode=mode,phase=phase)
        (folder/f'clock-check-{block}-{mode}-{phase}.json').write_text(
            json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        self.cancel.wait(.1)

    @staticmethod
    def save_manifest(folder, manifest):
        temporary = folder / 'manifest.tmp'
        temporary.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        temporary.replace(folder / 'manifest.json')

    def _block(self, run_id, c, block, mode, folder):
        if not c['continue_on_error']:
            return self._segment(run_id, c, block, mode, folder)
        rows = []
        total = c['count'] + c['warmup']
        for session in range(c['max_reconnects'] + 1):
            spec = dict(c, _sequence_start=len(rows), _session=session,
                        _remaining=total-len(rows))
            part, error = self._segment(run_id, spec, block, mode, folder)
            rows.extend(part)
            if not error or self.cancel.is_set():
                return rows, error
            # Only transport failures are recoverable. Role, clock and protocol
            # errors must never be hidden by the loss-experiment option.
            recoverable = error.split(':', 1)[0] in (
                'TimeoutError', 'ConnectionError', 'ConnectionResetError',
                'ConnectionAbortedError', 'BrokenPipeError', 'ConnectionRefusedError', 'OSError')
            if not recoverable or session == c['max_reconnects']:
                return rows, error
            if not part:
                row = dict.fromkeys(FIELDS, '')
                row.update(run_id=run_id, block=block, mode=mode,
                    split='calibration' if block <= c['calibration_blocks'] else 'evaluation',
                    sequence=len(rows), warmup=int(len(rows)<c['warmup']), status='error',
                    error='Session setup: '+error, one_way_valid=0, session=session)
                rows.append(row)
            if len(rows) >= total:
                return rows, None
            # No replacement of the failed observation; a new TCP session is
            # explicitly recorded and connection setup is outside timing.
            self.update(phase='recovering')
            if self.cancel.wait(c['timeout'] + c['gap_ms']/1000 + 11):
                return rows, None
        return rows, error

    def _segment(self, run_id, c, block, mode, folder):
        rows = []
        error = None
        remote = None
        report = None
        sock = None
        first = snapshot()
        mon = Monitor(first)
        mon.start()
        start_synced = False
        try:
            host, port = (c['receiver_host'],c['receiver_port']) if mode == 'direct' else (c['relay_host'],c['relay_port'])
            sock = connect(host,port,c['timeout'],c['nodelay'])
            spec = dict(version=VERSION, run_id=run_id, block=block, mode=mode, size=c['size'],
                        timeout=c['timeout'], gap_ms=c['gap_ms'], nodelay=c['nodelay'],
                        session=c.get('_session',0), start_sequence=c.get('_sequence_start',0))
            send_json(sock,spec,30)
            remote = recv_json(sock,30)
            if 'error' in remote:
                raise RuntimeError(remote['error'])
            if remote['role'] != ('receiver' if mode == 'direct' else 'relay'):
                raise ValueError('잘못된 역할의 서버 주소입니다.')
            if mode == 'relay' and remote.get('target') != [c['receiver_host'],c['receiver_port']]:
                raise ValueError('M의 전달 대상이 이 실험의 B 주소·포트와 다릅니다.')
            if not matching_code(remote,code_hash()):
                raise ValueError('A/B/M 코드 버전 불일치. 동일한 소스를 배포하세요.')
            start_synced = bool(first['synced'] and synced(remote))
            if c['require_sync'] and not start_synced:
                raise ValueError('A/B/M 시계 동기화 확인 실패. 환경 기록을 확인하세요. 로컬 기능 점검에만 동기화 필수를 해제하세요.')
            ident = uuid.UUID(run_id).bytes
            start = c.get('_sequence_start',0)
            packets = [frame(ident,seq,c['size']) for seq in
                       range(start, start+c.get('_remaining',c['warmup']+c['count']))]
            hashes = [digest(p) for p in packets]
            self.update(phase='measuring')
            for index, data in enumerate(packets):
                seq = start + index
                if self.cancel.is_set():
                    break
                row = dict.fromkeys(FIELDS,'')
                row.update(run_id=run_id,block=block,mode=mode,
                           split='calibration' if block <= c['calibration_blocks'] else 'evaluation',
                           sequence=seq,warmup=int(seq<c['warmup']),status='ok',
                           clock_synced_at_start=int(start_synced),one_way_valid=0,
                           session=c.get('_session',0))
                try:
                    sock.settimeout(c['timeout'])
                    t0 = time.perf_counter_ns()
                    ta = time.time_ns()
                    sock.sendall(data)
                    raw = recv_exact(sock, ACK.size, c['timeout'])
                    t1 = time.perf_counter_ns()
                    end_wall = time.time_ns()
                    magic, ack_id, ack_seq, tb, m_ns, sha = ACK.unpack(raw)
                    if (magic,ack_id,ack_seq,sha) != (b'ACK!',ident,seq,hashes[index]):
                        raise ValueError('ACK ID/sequence/content verification failed')
                    span = abs((end_wall-ta)-(t1-t0))/1e6
                    row.update(ta_ns=ta,tb_ns=tb,one_way_ms=(tb-ta)/1e6,
                               rtt_ms=(t1-t0)/1e6,relay_process_ms=m_ns/1e6 if m_ns>=0 else '',
                               clock_span_error_ms=span)
                    # Detection of a large local wall-clock discontinuity, not an offset bound.
                    row['one_way_valid'] = int(start_synced and tb>=ta and span<=5)
                except Exception as exc:
                    error = f'{type(exc).__name__}: {exc}'
                    row.update(status='error',error=error)
                    rows.append(row)
                    break  # Never silently retry or replace a failed observation.
                rows.append(row)
                self.cancel.wait(c['gap_ms']/1000)
            if not error:
                sock.settimeout(30)
                sock.sendall(HEADER.pack(b'END!',ident,len(rows),HEADER.size))
                report = recv_json(sock,30)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
        finally:
            if sock:
                sock.close()
            samples = mon.stop()
            block_synced = all(x.get('synced',False) for x in samples) and report_synced(report)
            def receiver_samples(r):
                if not r:
                    return []
                return receiver_samples(r['downstream']) if r.get('downstream') else r.get('samples',[])
            endpoints = [samples, receiver_samples(report)]
            bounds = []
            for endpoint in endpoints:
                b = [x.get('clock_uncertainty_ms') for x in endpoint]
                bounds.append(max(b) if b and all(v is not None for v in b) else None)
            uncertainty = sum(bounds) if all(v is not None for v in bounds) else None
            for row in rows:
                row['clock_synced_block'] = int(block_synced)
                row['clock_uncertainty_ms'] = uncertainty if uncertainty is not None else ''
                if not block_synced or (c['require_sync'] and
                        (uncertainty is None or uncertainty > c['max_clock_uncertainty_ms'])):
                    row['one_way_valid'] = 0
            env = dict(local=samples,remote_start=remote,remote_end=report,error=error)
            suffix = f"-session-{c['_session']}" if '_session' in c else ''
            (folder/f'environment-{block}-{mode}{suffix}.json').write_text(json.dumps(env,indent=2),encoding='utf-8')
        return rows,error
