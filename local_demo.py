"""Local functional demo only: all three roles in one process, never research data."""
import argparse
import threading
from pathlib import Path
from services import Server
from web import make_server


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--ui-port',type=int,default=8000)
    parser.add_argument('--receiver-port',type=int,default=5000)
    parser.add_argument('--relay-port',type=int,default=5001)
    args=parser.parse_args()
    b=Server(('127.0.0.1',args.receiver_port),'receiver',output='results/demo-b')
    m=Server(('127.0.0.1',args.relay_port),'relay',target=b.server_address,output='results/demo-m')
    ui=make_server('127.0.0.1',args.ui_port,'results/demo-a')
    for server in [b,m]:
        threading.Thread(target=server.serve_forever,daemon=True).start()
    print(f'Local functional demo: http://127.0.0.1:{args.ui_port}/',flush=True)
    print(f'B port={args.receiver_port}, M port={args.relay_port}. Disable require-sync for LOCAL CHECK ONLY.',flush=True)
    try:
        ui.serve_forever()
    except KeyboardInterrupt:
        ui.runner.stop()
        if ui.runner.thread:
            ui.runner.thread.join(timeout=75)
    finally:
        for server in [m,b]:
            server.shutdown();server.server_close()
        ui.server_close()


if __name__=='__main__':
    main()
