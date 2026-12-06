"""Exp A part 2: mem/disk/internet via python, lifetime probe."""
import json
import time

from chalkcompute import Sandbox

PY_MEM = "import re;m=open('/proc/meminfo').read();print([l for l in m.splitlines() if 'MemTotal' in l or 'MemAvailable' in l])"
PY_INET = (
    "import urllib.request,time;"
    "t=time.monotonic();"
    "r=urllib.request.urlopen('https://example.com',timeout=15);"
    "r.read();print('example.com',r.status,f'{time.monotonic()-t:.2f}s')"
)
PY_DL = (
    "import urllib.request,time;"
    "t=time.monotonic();"
    "n=0;"
    "r=urllib.request.urlopen('https://speed.cloudflare.com/__down?bytes=104857600',timeout=180);"
    "\nwhile True:"
    "\n b=r.read(1<<20)"
    "\n if not b: break"
    "\n n+=len(b)"
    "\nprint(f'bytes={n} time={time.monotonic()-t:.2f}s MBps={n/1e6/(time.monotonic()-t):.1f}')"
)

results = {}

sb = Sandbox(image="python:3.12-slim", name="zs-basic2", cpu="1", memory="2Gi", lifetime="600s").run()
try:
    for k, code in [("mem", PY_MEM), ("internet", PY_INET), ("cpuinfo", "print(open('/proc/cpuinfo').read().count('processor'))")]:
        r = sb.exec("python", "-c", code, timeout_secs=60)
        results[k] = r.stdout_text.strip()
        print(k, "=>", r.stdout_text.strip(), "rc=", r.exit_code, r.stderr_text.strip()[:200])

    r = sb.exec("python", "-c", PY_DL, timeout_secs=200)
    results["download_100mb"] = r.stdout_text.strip()
    print("download:", r.stdout_text.strip(), "rc=", r.exit_code, r.stderr_text.strip()[:300])
finally:
    sb.terminate()

# lifetime probes
for life in ("86400s", "604800s"):
    try:
        sb = Sandbox(image="python:3.12-slim", name=f"zs-life-{life}", cpu="500m", memory="1Gi", lifetime=life).run()
        results[f"lifetime_{life}"] = "ACCEPTED"
        print(f"lifetime {life}: ACCEPTED")
        sb.terminate()
    except Exception as e:
        results[f"lifetime_{life}"] = f"REJECTED: {str(e)[:300]}"
        print(f"lifetime {life}: REJECTED {str(e)[:300]}")

print("===JSON===")
print(json.dumps(results, indent=1))
