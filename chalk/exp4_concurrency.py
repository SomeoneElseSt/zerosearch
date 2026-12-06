"""Exp D: concurrent sandbox burst + GPU retry."""
import concurrent.futures as cf
import json
import time

from chalkcompute import Sandbox

N = 20


def spawn(i):
    t0 = time.monotonic()
    try:
        sb = Sandbox(image="python:3.12-slim", name=f"zs-conc-{i}",
                     cpu="500m", memory="1Gi", lifetime="300s").run()
        create_s = time.monotonic() - t0
        return sb, create_s, None
    except Exception as e:
        return None, time.monotonic() - t0, str(e)[:200]


def main():
    t0 = time.monotonic()
    boxes = []
    with cf.ThreadPoolExecutor(N) as ex:
        futs = [ex.submit(spawn, i) for i in range(N)]
        for f in futs:
            sb, dt, err = f.result()
            if sb:
                boxes.append((sb, dt))
            else:
                print("FAILED:", err)
    total = time.monotonic() - t0
    times = sorted(d for _, d in boxes)
    print(f"created {len(boxes)}/{N} in {total:.1f}s; create times "
          f"min={times[0]:.1f} med={times[len(times)//2]:.1f} max={times[-1]:.1f}s")

    # verify all alive
    ok = 0
    for sb, _ in boxes:
        r = sb.exec("true", timeout_secs=30)
        if r.exit_code == 0:
            ok += 1
    print(f"exec ok on {ok}/{len(boxes)}")

    for sb, _ in boxes:
        sb.terminate()
    print("terminated all")

    # GPU retry — single attempt
    try:
        t1 = time.monotonic()
        sb = Sandbox(image="nvidia/cuda:12.4.1-base-ubuntu22.04", name="zs-gpu-retry",
                     cpu="2", memory="8Gi", gpu="nvidia-l4", lifetime="300s").run()
        dt = time.monotonic() - t1
        r = sb.exec("nvidia-smi", "--query-gpu=name", "--format=csv", timeout_secs=60)
        print(f"GPU L4: create={dt:.1f}s smi rc={r.exit_code} out={r.stdout_text.strip()}")
        sb.terminate()
    except Exception as e:
        print("GPU L4 retry failed:", str(e)[:300])

    print("===LIST===")
    remaining = Sandbox.list_all()
    print("remaining sandboxes:", len(remaining) if remaining is not None else "?")
    for s in (remaining or []):
        print(" -", getattr(s, "id", s), getattr(s, "name", ""))


if __name__ == "__main__":
    main()
