"""Local driver for the GPU probe. Deploy app.py first.

    uv run python run.py cold            # cold start + nvidia-smi per GPU type
    uv run python run.py fanout 8        # parallel containers
    uv run python run.py io L4 32 us-east  # volume read + JPEG decode (GPU, first shard, region)
    uv run python run.py sandbox cpu     # CPU Sandbox -> gateway / SDK -> function
    uv run python run.py gpu-sandbox     # Sandbox with a GPU attached
    uv run python run.py events          # dump the timeline Dict
"""

import contextlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import modal

from config import (
    APP_NAME,
    CHEAPEST_PROBE_GPU,
    EVENTS_DICT_NAME,
    GATEWAY_FUNCTION,
    GATEWAY_PROXY_TOKEN_NAME,
    GATEWAY_SECRET_NAME,
    PROBE_FUNCTION,
    PROBE_GPUS,
)

CALL_TIMEOUT_SECONDS = 300
HOLD_SECONDS = 30
MODAL_ENVIRONMENT = "main"
SERVICE_USER_NAME = "zerosearch-gpu-vm"
SERVICE_USER_TTL_SECONDS = 3600
SANDBOX_TIMEOUT_SECONDS = 600
GPU_SANDBOX_TIMEOUT_SECONDS = 180
EXEC_TIMEOUT_SECONDS = 360
IO_MAIN_FILES = 5000
IO_SWEEP_FILES = 1000
IO_SWEEP_THREADS = [1, 16, 256]
LOCAL_DIR = Path(__file__).parent


def show(label: str, value) -> None:
    print(f"{label}: {json.dumps(value, default=str)}", flush=True)


def probe_function(gpu: str) -> modal.Function:
    probe = modal.Function.from_name(APP_NAME, PROBE_FUNCTION)
    return probe if gpu == "cpu" else probe.with_options(gpu=gpu)


def cold_start(gpu: str) -> dict:
    submitted = time.time()
    try:
        result = probe_function(gpu).spawn(gpu, "cold-start").get(timeout=CALL_TIMEOUT_SECONDS)
    except (modal.exception.Error, TimeoutError) as error:
        return {"gpu": gpu, "error": f"{type(error).__name__}: {error}"[:300]}
    return {
        "gpu": gpu,
        "seconds_to_first_line": round(result["entered"] - submitted, 2),
        "round_trip_seconds": round(time.time() - submitted, 2),
        "region": result["region"],
        "cloud": result["cloud"],
        "nvidia_smi": result["nvidia_smi"],
    }


def run_cold(gpus: list[str]) -> None:
    with ThreadPoolExecutor(len(gpus)) as pool:
        for result in pool.map(cold_start, gpus):
            show("cold", result)


def peak_concurrency(results: list[dict]) -> int:
    changes = sorted([(r["entered"], 1) for r in results] + [(r["left"], -1) for r in results])
    running, peak = 0, 0
    for _, change in changes:
        running += change
        peak = max(peak, running)
    return peak


def run_fanout(count: int) -> None:
    hold = modal.Function.from_name(APP_NAME, "hold")
    submitted = time.time()
    calls = [hold.spawn(HOLD_SECONDS) for _ in range(count)]
    results = [call.get(timeout=CALL_TIMEOUT_SECONDS) for call in calls]
    delays = sorted(round(r["entered"] - submitted, 2) for r in results)
    show(
        "fanout",
        {
            "requested": count,
            "start_delays_seconds": delays,
            "all_running_after_seconds": delays[-1],
            "peak_concurrent": peak_concurrency(results),
            "distinct_containers": len({r["container_id"] for r in results}),
            "placements": sorted({f"{r['cloud']}/{r['region']}" for r in results}),
        },
    )


def run_io(gpu: str, first_shard: int, region: str) -> None:
    bench = modal.Function.from_name(APP_NAME, "io_bench").with_options(gpu=gpu, region=region)
    submitted = time.time()
    call = bench.spawn(gpu, first_shard, IO_MAIN_FILES, IO_SWEEP_FILES, IO_SWEEP_THREADS)
    result = call.get(timeout=CALL_TIMEOUT_SECONDS * 2)
    result["seconds_to_first_line"] = round(result.pop("entered") - submitted, 2)
    for key, value in result.items():
        show(f"io.{region}.{key}", value)


def ensure_gateway_secret() -> None:
    """Create a proxy token and store it straight into a Modal Secret; it is never printed."""
    if any(secret.name == GATEWAY_SECRET_NAME for secret in modal.Secret.objects.list()):
        return
    token = modal.Workspace.from_context().proxy_tokens.create(name=GATEWAY_PROXY_TOKEN_NAME)
    modal.Secret.objects.create(
        GATEWAY_SECRET_NAME, {"GATEWAY_KEY": token.token_id, "GATEWAY_SECRET": token.token_secret}
    )
    # A new proxy token reaches no environment until it is allowed into one.
    command = [sys.executable, "-m", "modal", "workspace", "proxy-tokens", "allow", token.token_id, MODAL_ENVIRONMENT]
    allowed = subprocess.run(command, capture_output=True, text=True)
    show("proxy_token_allowed", allowed.returncode == 0)


@contextlib.contextmanager
def temporary_api_token_secret():
    """A short-lived service user, passed as an unnamed Secret and deleted afterwards."""
    users = modal.Workspace.from_context().service_users
    token = users.create(SERVICE_USER_NAME, expires_in=SERVICE_USER_TTL_SECONDS)
    try:
        users.set_role(SERVICE_USER_NAME, MODAL_ENVIRONMENT, role="contributor")
        yield modal.Secret.from_dict({"GPU_TOKEN_ID": token.token_id, "GPU_TOKEN_SECRET": token.token_secret})
    finally:
        users.delete(SERVICE_USER_NAME, allow_missing=True)


def sandbox_image() -> modal.Image:
    return (
        modal.Image.debian_slim(python_version="3.12")
        .uv_pip_install("modal==1.7.0")
        .add_local_file(LOCAL_DIR / "vm.py", "/opt/vm.py", copy=True)
    )


@contextlib.contextmanager
def sandbox(**options):
    app = modal.App.lookup(APP_NAME)
    box = modal.Sandbox.create(app=app, **options)
    try:
        yield box
    finally:
        box.terminate()


def execute(box: modal.Sandbox, *command: str) -> dict:
    process = box.exec(*command, timeout=EXEC_TIMEOUT_SECONDS)
    stdout = process.stdout.read()
    stderr = process.stderr.read()
    return {"exit_code": process.wait(), "stdout": stdout.strip(), "stderr": stderr.strip()[-1500:]}


def run_in_vm(label: str, secrets: list[modal.Secret], *arguments: str) -> None:
    created = time.time()
    with sandbox(image=sandbox_image(), secrets=secrets, timeout=SANDBOX_TIMEOUT_SECONDS) as box:
        execute(box, "true")
        show(f"{label}.sandbox_ready_seconds", round(time.time() - created, 2))
        output = execute(box, "python", "/opt/vm.py", *arguments)
    show(label, output)


def run_sandbox(gpu: str) -> None:
    ensure_gateway_secret()
    url = modal.Function.from_name(APP_NAME, GATEWAY_FUNCTION).get_web_url()
    run_in_vm("vm.gateway", [modal.Secret.from_name(GATEWAY_SECRET_NAME)], "gateway", url, gpu)
    run_in_vm("vm.no_credentials", [], "no-credentials")
    with temporary_api_token_secret() as secret:
        run_in_vm("vm.sdk", [secret], "sdk", gpu)


def run_gpu_sandbox(gpu: str) -> None:
    image = modal.Image.debian_slim(python_version="3.12")
    created = time.time()
    try:
        with sandbox(image=image, gpu=gpu, runtime="gvisor", timeout=GPU_SANDBOX_TIMEOUT_SECONDS) as box:
            output = execute(box, "nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader")
            show("gpu_sandbox", {"gpu": gpu, "ready_seconds": round(time.time() - created, 2), **output})
    except modal.exception.Error as error:
        show("gpu_sandbox", {"gpu": gpu, "error": f"{type(error).__name__}: {error}"[:300]})


def run_events() -> None:
    events = modal.Dict.from_name(EVENTS_DICT_NAME)
    records = [value for _, value in sorted(events.items())]
    show("events.total", len(records))
    for record in records[-10:]:
        show("event", record)


def main() -> int:
    command, *arguments = sys.argv[1:] or [""]
    if command == "cold":
        run_cold(arguments or PROBE_GPUS)
        return 0
    if command == "fanout":
        run_fanout(int(arguments[0]))
        return 0
    if command == "io":
        run_io(arguments[0], int(arguments[1]), arguments[2])
        return 0
    if command == "sandbox":
        run_sandbox(arguments[0])
        return 0
    if command == "gpu-sandbox":
        run_gpu_sandbox(arguments[0] if arguments else CHEAPEST_PROBE_GPU)
        return 0
    if command == "events":
        run_events()
        return 0
    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
