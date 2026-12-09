"""Linux B ingress impairment, scoped to one sender and experimental TCP ports.

Run explicitly with sudo. No SSH/NTP matching and no changes to NIC root qdisc.
The IFB queue is shared by measurement and optional competing TCP traffic.
"""
import argparse
import ipaddress
import json
import math
import re
import signal
import subprocess
import time
from pathlib import Path

IFB = 'rlyifb0'


def run(*args):
    return subprocess.run(list(args), check=True, capture_output=True, text=True).stdout


def filters(device, source, ports):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,15}', device):
        raise ValueError('invalid interface')
    source = str(ipaddress.IPv4Address(source))
    if not ports or any(p not in (5000,5002) for p in ports):
        raise ValueError('Only experiment TCP ports 5000 and 5002 are allowed')
    return [['tc','filter','add','dev',device,'parent','ffff:','protocol','ip',
             'pref',str(49100+i),'flower','ip_proto','tcp','src_ip',source+'/32',
             'dst_port',str(port),'action','mirred','egress','redirect','dev',IFB]
            for i,port in enumerate(ports)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--interface',required=True)
    p.add_argument('--source',required=True,help='A source IPv4 as seen by B')
    p.add_argument('--loss',type=float,default=0,help='independent packet loss percent')
    p.add_argument('--rate-mbit',type=float,default=0,help='shared bottleneck rate; 0 means unset')
    p.add_argument('--queue-packets',type=int,default=100)
    p.add_argument('--competition',action='store_true',help='also redirect TCP 5002 into same queue')
    p.add_argument('--seconds',type=int,default=3600)
    p.add_argument('--log',default='network-condition.json')
    args=p.parse_args()
    commands=filters(args.interface,args.source,[5000,5002] if args.competition else [5000])
    if not (math.isfinite(args.loss) and 0<=args.loss<=10 and
            math.isfinite(args.rate_mbit) and 0<=args.rate_mbit<=100 and
            1<=args.seconds<=86400 and 1<=args.queue_packets<=10000):
        p.error('invalid condition bounds')
    if args.loss and args.rate_mbit:
        p.error('Use one factor at a time: loss or bottleneck rate')
    if args.competition and not args.rate_mbit:
        p.error('Competition requires a bottleneck rate')
    existing=json.loads(run('tc','-j','qdisc','show','dev',args.interface))
    if any(q['kind'] in ('ingress','clsact') for q in existing):
        p.error('Existing ingress/clsact found; refusing to change another configuration')
    if any(i['ifname']==IFB for i in json.loads(run('ip','-j','link','show'))):
        p.error('rlyifb0 already exists. Inspect and clean up the previous experiment first')
    state=dict(config=vars(args),started_ns=time.time_ns(),before=existing,samples=[])
    def save():
        Path(args.log).write_text(json.dumps(state,indent=2),encoding='utf-8')
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,interrupt)
    created_ifb=created_ingress=False
    try:
        run('modprobe','ifb')
        run('ip','link','add',IFB,'type','ifb'); created_ifb=True
        run('ip','link','set',IFB,'up')
        command=['tc','qdisc','add','dev',IFB,'root','handle','77:','netem',
                 'limit',str(args.queue_packets),'loss','random',str(args.loss)+'%']
        if args.rate_mbit:
            command += ['rate',str(args.rate_mbit)+'mbit']
        run(*command)
        run('tc','qdisc','add','dev',args.interface,'handle','ffff:','ingress'); created_ingress=True
        for command in commands:
            run(*command)
        print('Condition active on B ingress. Start Direct only. Ctrl+C removes it.',flush=True)
        end=time.monotonic()+args.seconds
        while time.monotonic()<end:
            state['samples'].append(dict(time_ns=time.time_ns(),
                qdisc=run('tc','-s','qdisc','show','dev',IFB)))
            save()
            time.sleep(min(5,max(0,end-time.monotonic())))
    except KeyboardInterrupt:
        pass
    finally:
        state['cleanup_errors']=[]
        for command in ([['tc','qdisc','del','dev',args.interface,'ingress']] if created_ingress else []) + (
                [['ip','link','del',IFB]] if created_ifb else []):
            try:
                run(*command)
            except subprocess.CalledProcessError as exc:
                state['cleanup_errors'].append(exc.stderr)
        state['finished_ns']=time.time_ns()
        save()
        if state['cleanup_errors']:
            raise RuntimeError('Cleanup incomplete; see condition log')


if __name__=='__main__':
    main()
