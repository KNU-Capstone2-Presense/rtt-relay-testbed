import io
import json
import threading
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from engine import DEFAULTS, Runner
from protocol import connect


def make_server(host, port, root='results', workers_file=None):
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError('운영 화면은 localhost에서만 실행할 수 있습니다. SSH 터널을 사용하세요.')
    runner = Runner(root)
    from campaign import Campaign
    campaign = Campaign(runner, workers_file)
    static = Path(__file__).parent / 'static'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Keep request URLs out of logs.

        def respond(self, code, body, content_type='application/json; charset=utf-8', filename=None):
            if not isinstance(body, bytes):
                body = json.dumps(body,ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            if filename:
                self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def allowed_request(self):
            authority = self.headers.get('Host', '')
            parsed = urlsplit('http://' + authority)
            if parsed.hostname not in ('127.0.0.1', 'localhost'):
                return False
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + authority:
                return False
            return self.headers.get('Sec-Fetch-Site') not in ('cross-site', 'same-site')

        def run_folder(self, run_id):
            return runner.root / str(uuid.UUID(run_id))

        def do_GET(self):
            if not self.allowed_request():
                return self.respond(403, {'error': 'SSH 터널의 localhost 주소로 접속하세요.'})
            path = urlsplit(self.path).path
            files = {'/':'index.html','/app.js':'app.js','/style.css':'style.css',
                     '/v2':'v2.html','/v2.js':'v2.js'}
            if path in files:
                mime = ('text/javascript' if path.endswith('.js') else
                        'text/css' if path.endswith('.css') else 'text/html')+'; charset=utf-8'
                return self.respond(200,(static/files[path]).read_bytes(),mime)
            try:
                if path == '/api/v2/workers':
                    return self.respond(200,{k:v.get('label',k) for k,v in campaign.workers.items()})
                if path == '/api/v2/jobs':
                    return self.respond(200,campaign.list())
                parts = path.strip('/').split('/')
                if len(parts)==5 and parts[:3]==['api','v2','jobs']:
                    folder=campaign.folder(parts[3])
                    if parts[4]=='analysis':
                        return self.respond(200,json.loads((folder/'comparison.json').read_text(encoding='utf-8')))
                    if parts[4]=='download':
                        job=json.loads((folder/'job.json').read_text(encoding='utf-8'))
                        if job['status'] in ('running','stopping'):
                            return self.respond(409,{'error':'측정 종료 후 다운로드하세요.'})
                        output=io.BytesIO()
                        with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
                            for file in folder.rglob('*'):
                                if file.is_file():
                                    z.write(file,str(file.relative_to(folder)))
                            if job.get('baseline'):
                                base=campaign.folder(job['baseline'])
                                for file in base.rglob('*'):
                                    if file.is_file():
                                        z.write(file,'baseline/'+str(file.relative_to(base)))
                        return self.respond(200,output.getvalue(),'application/zip',job['id']+'.zip')
                if path == '/api/state':
                    return self.respond(200,runner.status())
                if path == '/api/defaults':
                    return self.respond(200,DEFAULTS)
                if path == '/api/runs':
                    runs=[]
                    for file in sorted(runner.root.glob('*/manifest.json'),key=lambda p:p.stat().st_mtime,reverse=True):
                        runs.append(json.loads(file.read_text(encoding='utf-8')))
                    return self.respond(200,runs)
                parts = path.strip('/').split('/')
                if len(parts)==4 and parts[:2]==['api','runs']:
                    folder = self.run_folder(parts[2])
                    if parts[3]=='analysis':
                        return self.respond(200,json.loads((folder/'analysis.json').read_text(encoding='utf-8')))
                    if parts[3]=='download':
                        if runner.status().get('run_id')==parts[2] and runner.status()['status'] in ['running','stopping']:
                            return self.respond(409,{'error':'실험 종료 후 다운로드하세요.'})
                        if not folder.exists():
                            raise FileNotFoundError()
                        output=io.BytesIO()
                        with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
                            for file in folder.iterdir():
                                if file.is_file():
                                    z.write(file,file.name)
                        return self.respond(200,output.getvalue(),'application/zip',f'{parts[2]}.zip')
                self.respond(404,{'error':'not found'})
            except (ValueError,FileNotFoundError):
                self.respond(404,{'error':'결과가 없거나 아직 생성되지 않았습니다.'})

        def do_POST(self):
            if not self.allowed_request():
                return self.respond(403, {'error': 'SSH 터널의 localhost 주소로 접속하세요.'})
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                return self.respond(415, {'error': 'JSON 요청이 필요합니다.'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=32768:
                    raise ValueError('invalid request size')
                self.connection.settimeout(10)
                body=json.loads(self.rfile.read(length))
                if self.path=='/api/v2/start':
                    return self.respond(200,{'id':campaign.start(body)})
                if self.path=='/api/v2/stop':
                    campaign.stop()
                    return self.respond(200,{'ok':True})
                if self.path=='/api/start':
                    if campaign.thread and campaign.thread.is_alive():
                        raise ValueError('v2 비교 실험이 진행 중입니다. 기존 화면의 중복 측정은 차단합니다.')
                    return self.respond(200,{'run_id':runner.start(body)})
                if self.path=='/api/stop':
                    runner.stop()
                    return self.respond(200,{'ok':True})
                if self.path=='/api/check':
                    if runner.status().get('status') in ['running','stopping']:
                        raise ValueError('측정 중에는 연결 점검을 실행하지 않습니다.')
                    results={}
                    for label in ['receiver','relay']:
                        try:
                            with connect(body[label+'_host'],int(body[label+'_port']),3):
                                results[label]='TCP 연결 성공 (역할·시계·M→B 연결은 실험 시작 시 확인)'
                        except (OSError,ValueError) as exc:
                            results[label]=str(exc)
                    return self.respond(200,results)
                self.respond(404,{'error':'not found'})
            except (ValueError,KeyError,TypeError,OverflowError,OSError) as exc:
                self.respond(400,{'error':str(exc)})

    server=ThreadingHTTPServer((host,port),Handler)
    server.runner=runner
    server.campaign=campaign
    return server
