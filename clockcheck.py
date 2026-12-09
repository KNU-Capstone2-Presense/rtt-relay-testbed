"""Diagnostic relative clock intervals; never changes system clocks or validity."""
import json
import struct
import time
from pathlib import Path
from protocol import connect, recv_exact, recv_json, send_json

REQUEST = struct.Struct('!4sI')
REPLY = struct.Struct('!4sIqqq')


def interval(t1, t2, t3, t4, elapsed_a, elapsed_b):
    lower, upper = t3-t4, t2-t1
    jump = max(abs((t4-t1)-elapsed_a), abs((t3-t2)-elapsed_b))
    valid = lower <= upper and elapsed_a >= 0 and elapsed_b >= 0 and t3 >= t2 and jump <= 100_000
    return dict(t1_ns=t1,t2_ns=t2,t3_ns=t3,t4_ns=t4,
        elapsed_a_ns=elapsed_a,elapsed_b_ns=elapsed_b,
        offset_lower_ms=lower/1e6,offset_upper_ms=upper/1e6,
        width_ms=(upper-lower)/1e6,midpoint_ms=(upper+lower)/2e6,
        wall_monotonic_discrepancy_ms=jump/1e6,valid=valid)


def serve(sock, spec, role):
    count = spec.get('count')
    if role != 'receiver' or type(count) is not int or not 1 <= count <= 100:
        raise ValueError('Clock check requires receiver and count 1..100')
    import socket
    sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
    send_json(sock,{'clock_check_version':1,'role':role},3)
    for seq in range(count):
        raw = recv_exact(sock,REQUEST.size,3)
        t2 = time.time_ns()
        m2 = time.perf_counter_ns()
        if REQUEST.unpack(raw) != (b'CLK?',seq):
            raise ValueError('Clock probe sequence mismatch')
        m3 = time.perf_counter_ns()
        t3 = time.time_ns()
        sock.sendall(REPLY.pack(b'CLK!',seq,t2,t3,m3-m2))


def probe(host,port,cancel,count=20):
    result = dict(schema_version=1,host=host,port=port,started_ns=time.time_ns(),
        status='running',samples=[],error='',
        interpretation='B minus A offset, conditional on stable clocks during each exchange. '
        'Not a confidence interval or a block-wide error guarantee. No symmetry assumed for endpoints; '
        'midpoint is not a verified offset. Software timestamp error remains. '
        'No intersection across probes and no automatic correction.')
    try:
        with connect(host,port,3,True) as sock:
            send_json(sock,{'operation':'clock_check','count':count},3)
            meta=recv_json(sock,3)
            if meta.get('clock_check_version') != 1 or meta.get('role') != 'receiver':
                raise ValueError('Clock check unavailable: '+str(meta))
            for seq in range(count):
                if cancel.is_set():
                    result['status']='cancelled'
                    break
                packet=REQUEST.pack(b'CLK?',seq)
                m1=time.perf_counter_ns()
                t1=time.time_ns()
                sock.sendall(packet)
                raw=recv_exact(sock,REPLY.size,3)
                t4=time.time_ns()
                m4=time.perf_counter_ns()
                magic,other_seq,t2,t3,elapsed_b=REPLY.unpack(raw)
                if (magic,other_seq)!=(b'CLK!',seq):
                    raise ValueError('Clock reply sequence mismatch')
                result['samples'].append(dict(sequence=seq,**interval(t1,t2,t3,t4,m4-m1,elapsed_b)))
                if seq+1<count:
                    cancel.wait(.01)
            else:
                result['status']='completed'
    except Exception as exc:
        result.update(status='failed',error=type(exc).__name__+': '+str(exc))
    result['finished_ns']=time.time_ns()
    good=[s for s in result['samples'] if s['valid']]
    result['valid_count']=len(good)
    result['narrowest_exchange']=min(good,key=lambda s:s['width_ms']) if good else None
    return result


def summaries(folder):
    result=[]
    for path in sorted(Path(folder).glob('clock-check-*.json')):
        data=json.loads(path.read_text(encoding='utf-8'))
        result.append({k:v for k,v in data.items() if k!='samples'})
    return result
