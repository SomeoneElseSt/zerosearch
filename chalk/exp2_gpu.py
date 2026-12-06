"""Exp B: GPU availability + cold start. Tries several GPU types."""
import json
import time

from chalkcompute import Sandbox

GPUS = ["nvidia-l4", "nvidia-t4", "nvidia-l40s"]
IMAGE = "nvidia/cuda:12.4.1-base-ubuntu22.04"

results = {}
for gpu in GPUS:
    t0 = time.monotonic()
    try:
        sb = Sandbox(
            image=IMAGE,
            name=f"zs-gpu-{gpu}",
            cpu="2",
            memory="8Gi",
            gpu=gpu,
            lifetime="300s",
        ).run()
        create_s = time.monotonic() - t0
        t1 = time.monotonic()
        r = sb.exec("nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv", timeout_secs=60)
        smi_s = time.monotonic() - t1
        print(f"{gpu}: create={create_s:.1f}s smi={smi_s:.1f}s rc={r.exit_code}")
        print(r.stdout_text.strip())
        if r.exit_code != 0:
            print("ERR:", r.stderr_text[:500])
        results[gpu] = {
            "create_s": round(create_s, 1),
            "nvidia_smi_s": round(smi_s, 1),
            "smi_out": r.stdout_text.strip(),
            "rc": r.exit_code,
        }
        sb.terminate()
    except Exception as e:
        dt = time.monotonic() - t0
        results[gpu] = {"error": str(e)[:500], "elapsed_s": round(dt, 1)}
        print(f"{gpu}: FAILED after {dt:.1f}s: {str(e)[:300]}")

print("===JSON===")
print(json.dumps(results, indent=1))
