"""Run with no arguments to open the A operator service on localhost."""
import argparse
import json
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description='Application-layer relay latency testbed')
    sub=parser.add_subparsers(dest='role')
    ui=sub.add_parser('ui',help='A web operator interface')
    ui.add_argument('--host',default='127.0.0.1')
    ui.add_argument('--port',type=int,default=8000)
    ui.add_argument('--output',default='results')
    ui.add_argument('--workers',help='JSON map of remote sender localhost SSH tunnel URLs')
    for role in ['receiver','relay']:
        p=sub.add_parser(role)
        p.add_argument('--host',default='0.0.0.0')
        p.add_argument('--port',type=int,default=5000)
        p.add_argument('--output',default='results')
        if role=='relay':
            p.add_argument('--target-host',required=True)
            p.add_argument('--target-port',type=int,default=5000)
    sender=sub.add_parser('sender',help='Optional A command line runner')
    sender.add_argument('--config',required=True)
    sender.add_argument('--output',default='results')
    args=parser.parse_args()
    if args.role in (None,'ui'):
        from web import make_server
        host=getattr(args,'host','127.0.0.1')
        server=make_server(host,getattr(args,'port',8000),getattr(args,'output','results'),
                           getattr(args,'workers',None))
        print(f'A 운영 화면: http://127.0.0.1:{server.server_port}/',flush=True)
        print('AWS에서는 SSH 포트 포워딩으로 접속하세요. 브라우저 요청은 측정 구간에 포함되지 않습니다.',flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.runner.stop()
            if server.runner.thread:
                server.runner.thread.join(timeout=75)
        finally:
            server.server_close()
    elif args.role=='sender':
        from engine import Runner
        runner=Runner(args.output)
        ident=runner.start(json.loads(Path(args.config).read_text(encoding='utf-8')))
        print('Run:',ident,flush=True)
        try:
            runner.thread.join()
        except KeyboardInterrupt:
            runner.stop()
            runner.thread.join()
        print(json.dumps(runner.status(),ensure_ascii=False))
        if runner.status()['status']=='failed':
            raise SystemExit(1)
    else:
        from services import Server
        target=(args.target_host,args.target_port) if args.role=='relay' else None
        with Server((args.host,args.port),args.role,target,args.output) as server:
            print(f'{args.role}: {args.host}:{server.server_address[1]} / target={target}',flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__=='__main__':
    main()
