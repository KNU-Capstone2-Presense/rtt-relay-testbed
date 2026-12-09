"""A0 controller. Workers are loopback HTTP services reached through SSH tunnels.

Control traffic is not in the measured path. Run IDs are persisted before polling;
restart resumes monitoring, never silently starts a replacement experiment.
"""
import io
import json
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from comparison import compare
from engine import validate


def write_json(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


class Campaign:
    def __init__(self, runner, workers_file=None):
        self.runner = runner
        self.root = runner.root.parent / (runner.root.name + '-v2')
        self.root.mkdir(parents=True, exist_ok=True)
        self.workers = {'A0': {'label':'기준 송신 A₀ (현재 서버)', 'url':None}}
        if workers_file:
            workers = json.loads(Path(workers_file).read_text(encoding='utf-8'))
            for key, worker in workers.items():
                if key == 'A0':
                    raise ValueError('A0 is reserved for the local sender')
                parsed = urlsplit(worker['url'])
                if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1','localhost')
                        or parsed.username or parsed.password or parsed.path not in ('','/')
                        or parsed.query or parsed.fragment or not parsed.port):
                    raise ValueError('Worker URL must be a localhost SSH tunnel with explicit port')
                self.workers[key] = worker
        self.lock = threading.Lock()
        self.thread = None
        self.cancel = threading.Event()
        self.current = None
        for job in self.list():
            if job['status'] in ('running','stopping'):
                # Only resume jobs with a known remote run ID. An ambiguous start
                # needs operator inspection rather than a duplicate submission.
                if job.get('worker_run_id') and job['worker'] in self.workers:
                    self.current = job
                    self.thread = threading.Thread(target=self._watch, args=(job,), daemon=True)
                    self.thread.start()
                    break
                job.update(status='failed', error='시작 응답을 기록하지 못했습니다. 송신 서버 기록을 확인하세요.')
                self.save(job)

    def folder(self, ident):
        return self.root / str(uuid.UUID(ident))

    def save(self, job):
        write_json(self.folder(job['id'])/'job.json', job)

    def list(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in
                sorted(self.root.glob('*/job.json'), key=lambda p:p.stat().st_mtime, reverse=True)]

    def call(self, worker, path, data=None, binary=False):
        if worker == 'A0':
            if path == '/api/state':
                return self.runner.status()
            if path == '/api/start':
                return {'run_id':self.runner.start(data)}
            if path == '/api/stop':
                self.runner.stop()
                return {'ok':True}
            raise ValueError('unsupported local call')
        req = Request(self.workers[worker]['url'].rstrip('/')+path,
            data=json.dumps(data).encode() if data is not None else None,
            headers={'Content-Type':'application/json'} if data is not None else {})
        with urlopen(req, timeout=15) as response:
            payload = response.read(128*1024*1024+1)
            if len(payload) > 128*1024*1024:
                raise ValueError('result exceeds 128 MiB')
            return payload if binary else json.loads(payload)

    def start(self, raw):
        worker = raw['worker']
        if worker not in self.workers:
            raise ValueError('등록되지 않은 송신 서버입니다.')
        config = validate(raw['config'])
        kind = raw['kind']
        if kind not in ('baseline','condition'):
            raise ValueError('invalid kind')
        if not raw.get('environment_confirmed'):
            raise ValueError('실제 부하·네트워크 설정 확인이 필요합니다.')
        baseline = raw.get('baseline')
        if kind == 'baseline':
            if worker != 'A0' or config['modes'] != ['direct','relay'] or config['calibration_blocks'] < 1:
                raise ValueError('기준은 A0의 Direct+Relay와 기준 설정 회차가 필요합니다.')
            if config['load'] != 'idle':
                raise ValueError('기준 Relay는 추가 부하가 없는 상태에서 측정하세요.')
        else:
            if config['modes'] != ['direct']:
                raise ValueError('비교 조건은 Direct만 측정합니다.')
            b = json.loads((self.folder(baseline)/'job.json').read_text(encoding='utf-8'))
            if b['kind'] != 'baseline' or b['status'] != 'completed':
                raise ValueError('완료된 기준 실험을 선택하세요.')
            for key in ('size','gap_ms','nodelay','timeout','require_sync','max_clock_uncertainty_ms'):
                if config[key] != b['config'][key]:
                    raise ValueError('기준과 측정 설정이 다릅니다: '+key)
            if config['one_way_analysis'] != b['config'].get('one_way_analysis', 'quality_filtered'):
                raise ValueError('기준과 편도 분석 모드가 다릅니다. 새 기준이 필요합니다.')
            if config['clock_check'] != b['config'].get('clock_check', False):
                raise ValueError('기준과 상대 시계 점검 설정이 다릅니다. 같은 설정으로 새 기준을 측정하세요.')
            if config['receiver_host'] != b['config']['receiver_host'] or config['receiver_port'] != b['config']['receiver_port']:
                raise ValueError('기준과 동일한 수신 서버 B를 사용하세요.')
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError('진행 중인 비교 실험을 먼저 완료하거나 중지하세요.')
            if self.runner.status()['status'] in ('running','stopping'):
                raise ValueError('기존 화면의 측정이 진행 중입니다.')
            ident = str(uuid.uuid4())
            self.folder(ident).mkdir()
            job = dict(id=ident, kind=kind, worker=worker, baseline=baseline,
                config=config, status='running', started_ns=time.time_ns(),
                worker_run_id=None, error='', environment_confirmed=True)
            self.current = job
            self.cancel.clear()
            self.save(job)
            try:
                job['worker_run_id'] = self.call(worker,'/api/start',config)['run_id']
                self.save(job)
            except Exception as exc:
                job.update(status='failed',error='시작 실패 또는 응답 불명확: '+str(exc))
                self.save(job)
                raise ValueError(job['error'])
            self.thread = threading.Thread(target=self._watch,args=(job,),daemon=True)
            self.thread.start()
            return ident

    def stop(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                self.cancel.set()

    def collect(self, job):
        ident = str(uuid.UUID(job['worker_run_id']))
        destination = self.folder(job['id'])/'data'
        destination.mkdir(exist_ok=True)
        if job['worker'] == 'A0':
            import shutil
            for file in (self.runner.root/ident).iterdir():
                if file.is_file() and file.suffix in ('.json','.csv'):
                    shutil.copy2(file,destination/file.name)
        else:
            payload = self.call(job['worker'],f'/api/runs/{ident}/download',binary=True)
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                if sum(i.file_size for i in archive.infolist()) > 256*1024*1024:
                    raise ValueError('uncompressed result exceeds 256 MiB')
                for info in archive.infolist():
                    if '/' in info.filename or '\\' in info.filename or Path(info.filename).suffix not in ('.json','.csv'):
                        raise ValueError('invalid archive entry')
                    (destination/info.filename).write_bytes(archive.read(info))
        manifest = json.loads((destination/'manifest.json').read_text(encoding='utf-8'))
        if manifest['run_id'] != ident:
            raise ValueError('worker run ID mismatch')
        if job['kind'] == 'condition':
            baseline = self.folder(job['baseline'])/'data'
            bm = json.loads((baseline/'manifest.json').read_text(encoding='utf-8'))
            if manifest['code_sha256'] != bm['code_sha256']:
                raise ValueError('기준과 코드 버전이 다릅니다. 같은 코드로 새 기준을 측정하세요.')
        else:
            baseline = destination
        result = compare(baseline,destination)
        result.update(name=job['config']['name'], baseline_id=job.get('baseline') or job['id'],
                      config=job['config'], measurement_status=manifest['status'])
        write_json(self.folder(job['id'])/'comparison.json',result)
        import csv
        with (self.folder(job['id'])/'comparison.csv').open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=['metric','target_detection','threshold_ms',
                'direct_n','relay_n','frr','far','observed_detection','baseline_frr',
                'direct_mean_ms','relay_mean_ms','baseline_direct_mean_ms'])
            writer.writeheader()
            for metric, data in result['metrics'].items():
                for point in data['operating_points']:
                    row={k:v for k,v in point.items() if k in writer.fieldnames}
                    row.update(metric=metric,direct_mean_ms=data['groups']['direct']['mean'],
                        relay_mean_ms=data['groups']['relay']['mean'],
                        baseline_direct_mean_ms=data['groups']['baseline_direct']['mean'])
                    writer.writerow(row)
        return manifest['status']

    def _watch(self, job):
        while True:
            try:
                if self.cancel.is_set():
                    state = self.call(job['worker'],'/api/state')
                    if state.get('run_id') == job['worker_run_id']:
                        self.call(job['worker'],'/api/stop',{})
                    job['status'] = 'stopping'
                state = self.call(job['worker'],'/api/state')
                job['progress'] = state
                job['error'] = ''
                # After a worker restart state may be idle: try saved artifacts.
                if state.get('run_id') != job['worker_run_id'] or state['status'] not in ('running','stopping'):
                    final = self.collect(job)
                    if final in ('running','stopping'):
                        job.update(status='failed',error='송신 서비스가 중단되었습니다. 부분 기록을 확인하세요.')
                    else:
                        job.update(status=final,finished_ns=time.time_ns())
                    self.save(job)
                    return
                self.save(job)
            except (ValueError, KeyError, zipfile.BadZipFile) as exc:
                job.update(status='failed',error='결과 검증 실패: '+str(exc))
                self.save(job)
                return
            except OSError as exc:
                job['error'] = '연결/결과 확인 필요: '+str(exc)
                self.save(job)
                if self.cancel.is_set():
                    job.update(status='failed',error=job['error']+' 원격 실행 중지는 송신 서버에서 확인하세요.')
                    self.save(job)
                    return
            time.sleep(2)
