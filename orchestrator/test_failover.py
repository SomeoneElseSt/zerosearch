"""Force a provider failover: sandbox with a bad Modal model id, watch the driver
switch to SubQ. Run: uv run --with modal python test_failover.py [--good-model]
"""

import json
import sys
import threading
import time

import modal

sys.path.insert(0, "../sandbox")
import pi_sandbox  # noqa: E402

DRIVER_PATH = "/opt/pi/driver.py"
GOOD_MODEL = "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct"
BAD_MODEL = "nonexistent-model-id-000"


def main() -> int:
    good = "--good-model" in sys.argv
    burst = "--burst" in sys.argv
    model_id = GOOD_MODEL if (good or burst) else BAD_MODEL
    app = modal.App.lookup(pi_sandbox.APP_NAME, create_if_missing=True)
    image = pi_sandbox.build_image()
    secrets = [modal.Secret.from_name(pi_sandbox.PROXY_SECRET_NAME),
               modal.Secret.from_name("subq-api")]
    sb = modal.Sandbox.create(app=app, image=image, secrets=secrets, timeout=900)
    print("sandbox", sb.object_id, "model:", model_id, "burst:", burst, flush=True)
    try:
        for path, content in pi_sandbox.pi_config_files(model_id).items():
            sb.filesystem.write_text(content, path)
        sb.filesystem.copy_from_local("driver.py", DRIVER_PATH)
        if burst:
            sb.filesystem.copy_from_local("burst.py", "/opt/pi/burst.py")
            bp = sb.exec("python3", "/opt/pi/burst.py")
            threading.Thread(target=lambda: print("[burst]", bp.stdout.read()[:200], flush=True),
                             daemon=True).start()
        proc = sb.exec("python3", DRIVER_PATH, "--max-seconds", "600",
                       "--model-name", model_id)
        events = []

        def reader():
            for chunk in proc.stdout:
                for line in chunk.split("\n"):
                    if line.strip():
                        events.append(line)
                        print("<<", line[:300], flush=True)

        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + 60
        while time.time() < deadline and not any('"ready"' in e for e in events):
            time.sleep(1)
        proc.stdin.write(json.dumps({"cmd": "prompt", "message":
            "Say the single word 'ok' and nothing else."}).encode() + b"\n")
        proc.stdin.drain()
        # run until a settled record or 4 min
        deadline = time.time() + 240
        while time.time() < deadline:
            if any('"driver": "settled"' in e for e in events):
                break
            time.sleep(2)
        switched = any('provider_switch' in e for e in events)
        print("\n=== switched:", switched)
        if not good:
            print("=== EXPECT switch to", "subq-savant-latest" if not good else "-")
        proc.stdin.write(json.dumps({"cmd": "shutdown"}).encode() + b"\n")
        proc.stdin.drain()
        try:
            code = proc.wait(timeout=30)
        except Exception:
            code = -1
        print("exit", code)
        return 0 if (switched or good) else 1
    finally:
        sb.terminate(wait=True)
        print("terminated", sb.object_id)


if __name__ == "__main__":
    sys.exit(main())
