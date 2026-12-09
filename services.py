import csv
import json
import socket
import socketserver
import threading
import time
import uuid
from pathlib import Path

from monitor import Monitor, snapshot
from protocol import ACK, HEADER, VERSION, connect, digest, receive_frame, recv_exact, recv_json, send_json


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, role, target=None, output='results', timeout=30):
        self.role, self.target = role, target
        self.output, self.timeout = Path(output), timeout
        self.active = threading.Lock()
        super().__init__(address, Handler)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        server = self.server
        if not server.active.acquire(blocking=False):
            try:
                send_json(self.request, {'error': 'Server busy: another session is active'}, 2)
            except OSError:
                pass
            return
        downstream = None
        monitor = None
        rows = []
        folder = None
        error = None
        completed = False
        try:
            spec = recv_json(self.request, 10)
            if spec.get('operation') == 'clock_check':
                from clockcheck import serve
                serve(self.request, spec, server.role)
                return
            run_id = str(uuid.UUID(spec['run_id']))
            block = int(spec['block'])
            size = int(spec['size'])
            if spec.get('version') != VERSION or not 1 <= block <= 10000 or not HEADER.size <= size <= 1048576:
                raise ValueError('invalid session configuration')
            timeout = min(120.0, max(5.0, float(spec['timeout']) + float(spec['gap_ms']) / 1000 + 5))
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, int(spec['nodelay']))
            initial = snapshot()
            session = int(spec.get('session',0))
            if not 0 <= session <= 100 or spec['mode'] not in ('direct','relay'):
                raise ValueError('invalid session')
            folder = server.output / run_id / f"{server.role}-block-{block}-{spec['mode']}-session-{session}"
            folder.mkdir(parents=True, exist_ok=False)
            from engine import code_hash
            meta = {'role': server.role, 'environment': initial, 'code_sha256': code_hash(),
                    'listen': server.server_address, 'peer': self.client_address,
                    'target': server.target}
            if server.role == 'relay':
                downstream = connect(*server.target, timeout, spec['nodelay'])
                send_json(downstream, spec, timeout)
                other = recv_json(downstream, timeout)
                if 'error' in other:
                    raise RuntimeError(other['error'])
                meta['downstream'] = other
            monitor = Monitor(initial)
            monitor.start()
            send_json(self.request, meta, timeout)
            expected = int(spec.get('start_sequence',0))
            while True:
                magic, ident, seq, data, tb = receive_frame(self.request, timeout)
                entered = time.perf_counter_ns()
                if ident != uuid.UUID(run_id).bytes:
                    raise ValueError('run ID mismatch')
                if magic == b'END!':
                    if downstream:
                        downstream.settimeout(timeout)
                        downstream.sendall(data)
                        other_report = recv_json(downstream, timeout)
                    else:
                        other_report = None
                    samples = monitor.stop()
                    monitor = None
                    self.persist(folder, rows, spec, samples, None)
                    send_json(self.request, {'role': server.role, 'samples': samples, 'downstream': other_report}, timeout)
                    completed = True
                    break
                if len(data) != size or seq != expected:
                    raise ValueError('message size or sequence mismatch')
                expected += 1
                if downstream:
                    downstream.settimeout(timeout)
                    m_ns = time.perf_counter_ns() - entered
                    downstream.sendall(data)
                    raw_ack = recv_exact(downstream, ACK.size, timeout)
                    ack_magic, ack_id, ack_seq, final_tb, _, sha = ACK.unpack(raw_ack)
                    if (ack_magic, ack_id, ack_seq) != (b'ACK!', ident, seq):
                        raise ValueError('downstream ACK mismatch')
                    reply = ACK.pack(b'ACK!', ident, seq, final_tb, m_ns, sha)
                    rows.append({'sequence': seq, 'receive_ns': tb, 'relay_process_ns': m_ns})
                else:
                    reply = ACK.pack(b'ACK!', ident, seq, tb, -1, digest(data))
                    rows.append({'sequence': seq, 'receive_ns': tb, 'relay_process_ns': -1})
                self.request.settimeout(timeout)
                self.request.sendall(reply)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
            try:
                if folder is None:
                    send_json(self.request, {'error': error}, 2)
            except OSError:
                pass
        finally:
            try:
                if monitor:
                    samples = monitor.stop()
                    if folder and not completed:
                        self.persist(folder, rows, spec, samples, error or 'connection interrupted')
            finally:
                if downstream:
                    downstream.close()
                server.active.release()

    @staticmethod
    def persist(folder, rows, spec, samples, error):
        (folder / 'environment.json').write_text(json.dumps({'config': spec, 'samples': samples, 'error': error}, indent=2), encoding='utf-8')
        with (folder / 'received.csv').open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['sequence', 'receive_ns', 'relay_process_ns'])
            writer.writeheader()
            writer.writerows(rows)
