"""Exp A: sandbox start time, CPU/RAM, disk, internet, lifetime acceptance."""
import json
import time

from chalkcompute import Sandbox


def main():
    results = {}

    # --- cold start timing (default image is Image.sandbox(); use slim public image) ---
    for run in (1, 2):
        t0 = time.monotonic()
        sb = Sandbox(
            image="python:3.12-slim",
            name=f"zs-basic-{run}",
            cpu="1",
            memory="2Gi",
            lifetime="600s",
        ).run()
        create_s = time.monotonic() - t0
        t1 = time.monotonic()
        r = sb.exec("python", "-c", "print('alive')")
        first_exec_s = time.monotonic() - t1
        print(f"run {run}: create={create_s:.2f}s first_exec={first_exec_s:.2f}s rc={r.exit_code}")
        results[f"start_run{run}"] = {"create_s": round(create_s, 2), "first_exec_s": round(first_exec_s, 2)}

        if run == 1:
            probes = {
                "nproc": "nproc",
                "mem": "free -m | head -2",
                "disk": "df -h / /tmp /workspace 2>/dev/null || df -h /",
                "uname": "uname -a",
                "internet_head": "curl -sS -o /dev/null -w '%{http_code} %{time_total}s' -m 15 https://example.com",
            }
            for k, cmd in probes.items():
                rr = sb.exec("sh", "-c", cmd, timeout_secs=30)
                results[k] = rr.stdout_text.strip()
                print(f"{k}: {rr.stdout_text.strip()} rc={rr.exit_code} err={rr.stderr_text.strip()[:200]}")

            # internet download speed: 100MB from cloudflare
            rr = sb.exec(
                "sh", "-c",
                "curl -sS -o /dev/null -w 'bytes=%{size_download} time=%{time_total} speed_Bps=%{speed_download}' -m 120 'https://speed.cloudflare.com/__down?bytes=104857600'",
                timeout_secs=130,
            )
            results["download_100mb"] = rr.stdout_text.strip()
            print("download_100mb:", rr.stdout_text.strip(), "rc=", rr.exit_code, rr.stderr_text.strip()[:300])
        sb.terminate()
        print(f"run {run} terminated")

    # --- max lifetime probe: does the API accept 24h+? ---
    try:
        sb = Sandbox(image="python:3.12-slim", name="zs-lifetime", cpu="500m", memory="512Mi", lifetime="86400s").run()
        info = sb.info()
        results["lifetime_86400_accepted"] = True
        results["lifetime_info"] = str(info)[:2000]
        print("lifetime 86400s ACCEPTED; info:", str(info)[:800])
        sb.terminate()
    except Exception as e:
        results["lifetime_86400_accepted"] = False
        results["lifetime_error"] = str(e)[:1000]
        print("lifetime 86400s REJECTED:", str(e)[:500])

    print("===JSON===")
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
