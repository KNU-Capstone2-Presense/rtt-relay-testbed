"""Optional receiver CPU load. Run explicitly on B, never enabled by a UI label."""
import argparse
import multiprocessing as mp
import os
import time


def worker(stop, percent):
    period=.1
    while not stop.is_set():
        start=time.perf_counter()
        until=start+period*percent/100
        while time.perf_counter()<until:
            pass
        stop.wait(max(0,period-(time.perf_counter()-start)))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--percent',type=float,default=70)
    parser.add_argument('--workers',type=int,default=os.cpu_count() or 1)
    parser.add_argument('--seconds',type=float,default=3600)
    args=parser.parse_args()
    if not 0<args.percent<=100 or not 1<=args.workers<=256 or not 0<args.seconds<=86400:
        parser.error('invalid load parameters')
    stop=mp.Event()
    processes=[mp.Process(target=worker,args=(stop,args.percent)) for _ in range(args.workers)]
    for p in processes:
        p.start()
    print(f'Target duty {args.percent}% per worker × {args.workers}; actual CPU must be monitored. Ctrl+C stops.',flush=True)
    try:
        stop.wait(args.seconds)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for p in processes:
            p.join(timeout=3)
            if p.is_alive():
                p.terminate()
                p.join()


if __name__=='__main__':
    main()
