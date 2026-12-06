"""Exp C: volume small-file + big-file throughput, writes and cold reads."""
import json
import time

from chalkcompute import Sandbox, Volume

N_FILES = 2000
FILE_BYTES = 300_000
N_DIRS = 64
BIG_BYTES = 500 * 1024 * 1024

SEED_PY = f"""
import os, time, concurrent.futures as cf
base = '/data/img'
os.makedirs(base, exist_ok=True)
for i in range({N_DIRS}):
    os.makedirs(base + '/s' + str(i).zfill(3), exist_ok=True)
chunk = os.urandom({FILE_BYTES})
paths = [base + '/s' + str(i % {N_DIRS}).zfill(3) + '/f' + str(i).zfill(5) + '.jpg'
         for i in range({N_FILES})]
t = time.monotonic()
def w(p):
    with open(p, 'wb') as f:
        f.write(chunk)
with cf.ThreadPoolExecutor(32) as ex:
    list(ex.map(w, paths))
dt = time.monotonic() - t
tot = {N_FILES} * {FILE_BYTES}
print('WRITE files=%d bytes=%d %.1fs %.1ff/s %.1fMB/s' % ({N_FILES}, tot, dt, {N_FILES}/dt, tot/1e6/dt))
t = time.monotonic()
with open('/data/big.bin', 'wb') as f:
    for _ in range({BIG_BYTES} // (16 << 20)):
        f.write(os.urandom(16 << 20))
dt = time.monotonic() - t
print('BIGWRITE bytes=%d %.1fs %.1fMB/s' % ({BIG_BYTES}, dt, {BIG_BYTES}/1e6/dt))
"""

READ_PY = """
import os, time, sys, concurrent.futures as cf
threads = int(sys.argv[1])
paths = []
for root, _, files in os.walk('/data/img'):
    for f in files:
        paths.append(os.path.join(root, f))
paths.sort()
t = time.monotonic()
n = 0
def rd(p):
    with open(p, 'rb') as f:
        return len(f.read())
if threads == 1:
    for p in paths:
        n += rd(p)
else:
    with cf.ThreadPoolExecutor(threads) as ex:
        for sz in ex.map(rd, paths):
            n += sz
dt = time.monotonic() - t
print('COLDREAD t=%d files=%d bytes=%d %.1fs %.1ff/s %.2fMB/s'
      % (threads, len(paths), n, dt, len(paths)/dt, n/1e6/dt))
"""

BIGREAD_PY = """
import time
t = time.monotonic()
n = 0
with open('/data/big.bin', 'rb') as f:
    while True:
        b = f.read(16 << 20)
        if not b:
            break
        n += len(b)
dt = time.monotonic() - t
print('BIGREAD bytes=%d %.1fs %.1fMB/s' % (n, dt, n/1e6/dt))
"""


def fresh(name, vol):
    return Sandbox(image="python:3.12-slim", name=name, cpu="2", memory="4Gi",
                   lifetime="900s", volumes=[vol.mount("/data")]).run()


def up(sb, code, path):
    sb.fs.upload_file(code.encode(), path)


def main():
    vol = Volume("zs-bench")
    results = {}

    sb = fresh("zs-seed", vol)
    try:
        up(sb, SEED_PY, "/tmp/seed.py")
        r = sb.exec("python", "/tmp/seed.py", timeout_secs=600)
        print(r.stdout_text, r.stderr_text[:500])
        results["seed"] = r.stdout_text.strip().splitlines()
    finally:
        sb.terminate()

    for threads in (1, 16, 64):
        t0 = time.monotonic()
        sb = fresh(f"zs-cold{threads}", vol)
        boot = time.monotonic() - t0
        try:
            up(sb, READ_PY, "/tmp/read.py")
            r = sb.exec("python", "/tmp/read.py", str(threads), timeout_secs=900)
            print(f"[fresh {threads}] boot={boot:.1f}s", r.stdout_text, r.stderr_text[:500])
            results[f"cold_{threads}"] = r.stdout_text.strip()
        finally:
            sb.terminate()

    sb = fresh("zs-bigread", vol)
    try:
        up(sb, BIGREAD_PY, "/tmp/bigread.py")
        r = sb.exec("python", "/tmp/bigread.py", timeout_secs=300)
        print(r.stdout_text, r.stderr_text[:500])
        results["bigread"] = r.stdout_text.strip()
    finally:
        sb.terminate()

    print("===JSON===")
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
