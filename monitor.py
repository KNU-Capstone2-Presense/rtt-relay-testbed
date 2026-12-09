"""Best-effort environmental metadata. Unavailable is never treated as synced."""
import platform
import shutil
import subprocess
import threading
import time
import re


def snapshot():
    result = {'time_ns': time.time_ns(), 'host': platform.node(),
              'os': platform.platform(), 'python': platform.python_version(),
              'chrony_available': False, 'synced': False}
    if shutil.which('chronyc'):
        try:
            tracking = subprocess.run(['chronyc', 'tracking'], capture_output=True,
                                      text=True, timeout=2)
            sources = subprocess.run(['chronyc', 'sources', '-v'], capture_output=True,
                                     text=True, timeout=2)
            result.update(chrony_available=tracking.returncode == 0,
                          tracking=tracking.stdout, sources=sources.stdout,
                          synced=tracking.returncode == 0 and any(
                              line.startswith('Leap status') and line.split(':', 1)[-1].strip() == 'Normal'
                              for line in tracking.stdout.splitlines()))
            numbers = {}
            for line in tracking.stdout.splitlines():
                if ':' in line:
                    key, value = line.split(':', 1)
                    match = re.search(r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?', value)
                    if match:
                        numbers[key.strip()] = float(match.group())
            # Conservative chrony-derived estimate, not a measured A/B offset
            # or a guarantee that true clock error is below this value.
            if all(k in numbers for k in ('System time','Root delay','Root dispersion')):
                result['clock_uncertainty_ms'] = 1000*(abs(numbers['System time']) +
                    abs(numbers['Root delay'])/2 + abs(numbers['Root dispersion']))
                result['clock_estimates_seconds'] = numbers
        except (OSError, subprocess.TimeoutExpired) as exc:
            result['clock_error'] = str(exc)
    try:
        with open('/proc/stat') as f:
            values = [int(v) for v in f.readline().split()[1:9]]
        result['cpu_ticks'] = values
    except (OSError, ValueError):
        pass
    if platform.system() == 'Linux':
        for name in ('net/snmp', 'net/netstat', 'net/dev'):
            try:
                with open('/proc/'+name) as f:
                    result[name] = f.read()
            except OSError:
                pass
        if shutil.which('tc'):
            try:
                result['qdisc'] = subprocess.run(['tc','-s','qdisc','show'],
                    capture_output=True,text=True,timeout=2).stdout
            except (OSError, subprocess.TimeoutExpired):
                pass
    return result


class Monitor:
    def __init__(self, first=None, interval=5):
        self.samples = [first or snapshot()]
        self.stop_event = threading.Event()
        self.interval = interval
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        while not self.stop_event.wait(self.interval):
            current = snapshot()
            previous = self.samples[-1]
            if 'cpu_ticks' in previous and 'cpu_ticks' in current:
                changes = [b-a for a, b in zip(previous['cpu_ticks'], current['cpu_ticks'])]
                total = sum(changes)
                if total > 0:
                    current['cpu_percent'] = 100 * (total-changes[3]-changes[4]) / total
                    current['steal_percent'] = 100 * changes[7] / total
            self.samples.append(current)

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=5)
        self.samples.append(snapshot())
        return self.samples
