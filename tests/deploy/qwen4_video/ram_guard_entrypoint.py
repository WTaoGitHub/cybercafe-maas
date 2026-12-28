"""Print the temporary GPUStack entrypoint used by the 5070 B/C/D replay.

Run python3 -B tests/deploy/qwen4_video/ram_guard_entrypoint.py locally.
Use its full stdout (including line breaks) as the entrypoint on a private copy
of the Blackwell test backend. Keep its usual run command and disable retries.
Requires Python 3, /opt/basalt/launch and Linux MemAvailable in the container.
The wrapper becomes PID 1. It kills the launcher's process group on low RAM
or after 45 minutes, including startup. Remove it after the bounded test.
Sampling cannot guarantee protection from OOM or enforce a cgroup limit.
"""
import shlex


GUARD = """\
import os, sys, signal, time, subprocess


def avail():
    with open('/proc/meminfo') as f:
        return next(int(l.split()[1]) for l in f if l.startswith('MemAvailable:'))


floor = 1024 * 1024  # KiB
low = avail()
print('BCD GUARD ready', os.getpid(), low, flush=True)
if low < floor:
    sys.exit(41)
p = subprocess.Popen(['/opt/basalt/launch', *sys.argv[1:]], start_new_session=True)


def stop(*args):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
t = time.monotonic()
last = t
try:
    while p.poll() is None:
        a = avail()
        low = min(a, low)
        now = time.monotonic()
        if a < floor or now - t > 2700:
            stop()
            print('BCD GUARD stop', a, low, round(now - t, 2), flush=True)
            break
        if now - last >= 2:
            print('BCD GUARD kB', a, low, round(now - t, 2), flush=True)
            last = now
            low = a
        time.sleep(.02)
finally:
    stop()
sys.exit(p.wait() or 0)
"""


if __name__ == "__main__":
    print(shlex.join(["python3", "-B", "-c", GUARD]))
