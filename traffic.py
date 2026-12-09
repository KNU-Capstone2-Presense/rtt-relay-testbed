"""Bounded competing TCP traffic. Use with B ingress shared bottleneck."""
import argparse
import json
import socket
import socketserver
import time


class Sink(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        total=0
        start=time.monotonic()
        try:
            while time.monotonic()-start<86400:
                data=self.request.recv(65536)
                if not data:
                    break
                total+=len(data)
        except OSError:
            pass
        print(json.dumps(dict(received_bytes=total,seconds=time.monotonic()-start)),flush=True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='role',required=True)
    sink=sub.add_parser('sink'); sink.add_argument('--host',default='0.0.0.0')
    send=sub.add_parser('send'); send.add_argument('--host',required=True)
    send.add_argument('--seconds',type=int,default=3600)
    send.add_argument('--max-mib',type=int,default=512)
    for child in (sink,send):
        child.add_argument('--port',type=int,default=5002)
    a=p.parse_args()
    if a.role=='sink':
        with Server((a.host,a.port),Sink) as s:
            try: s.serve_forever()
            except KeyboardInterrupt: pass
    else:
        if not 1<=a.seconds<=86400 or not 1<=a.max_mib<=10240:
            p.error('invalid duration/byte budget')
        sent=0; start=time.monotonic()
        with socket.create_connection((a.host,a.port),10) as s:
            s.settimeout(5)
            try:
                while time.monotonic()-start<a.seconds and sent<a.max_mib*1024*1024:
                    data=bytes(min(16384,a.max_mib*1024*1024-sent))
                    sent+=s.send(data)
            except (KeyboardInterrupt,OSError) as exc:
                print(str(exc),flush=True)
        print(json.dumps(dict(sent_bytes=sent,seconds=time.monotonic()-start)),flush=True)


if __name__=='__main__':
    main()
