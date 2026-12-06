"""GPU probe app: nvidia-smi probe, fan-out holder, volume I/O + JPEG decode benchmark, HTTP gateway.

Deploy:  uv run modal deploy app.py     (from zerosearch/gpu)
"""

import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import modal

from config import (
    APP_NAME,
    CHEAPEST_PROBE_GPU,
    CPU_ONLY,
    PROBE_FUNCTION,
    PROBE_GPUS,
    VOLUME_MOUNT,
    VOLUME_NAME,
)
from events import timeline

PROBE_TIMEOUT_SECONDS = 120
BENCH_TIMEOUT_SECONDS = 600
BENCH_CPU = 8
BENCH_MEMORY_MIB = 16384
SHARD_COUNT = 256
MEGABYTE = 1_000_000
GPU_DECODE_BATCH = 64
MAIN_THREADS = 64
MAIN_BUDGET_SECONDS = 90
SWEEP_BUDGET_SECONDS = 30
SPREAD_SHARDS = 64
SPREAD_FILES_PER_SHARD = 30
LARGE_FILE = "coordinates/download_metadata.json"

DEFAULT_GPU = None if CPU_ONLY else CHEAPEST_PROBE_GPU

app = modal.App(APP_NAME)
volume = modal.Volume.from_name(VOLUME_NAME)
read_only_volumes = {VOLUME_MOUNT: volume.with_mount_options(read_only=True)}
LOCAL_MODULES = ("config", "events")
base_image = modal.Image.debian_slim(python_version="3.12").add_local_python_source(*LOCAL_MODULES)
torch_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("torch", "torchvision", "numpy")
    .add_local_python_source(*LOCAL_MODULES)
)
gateway_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi[standard]")
    .env({"ZS_CPU_ONLY": "1" if CPU_ONLY else "0"})
    .add_local_python_source(*LOCAL_MODULES)
)


def nvidia_smi() -> dict:
    if not shutil.which("nvidia-smi"):
        return {"exit_code": None, "output": "no GPU in this container"}
    query = "--query-gpu=name,memory.total,driver_version"
    result = subprocess.run(["nvidia-smi", query, "--format=csv,noheader"], capture_output=True, text=True)
    return {"exit_code": result.returncode, "output": (result.stdout or result.stderr).strip()}


# single_use_containers: every probe call is a cold start.
@app.function(
    image=base_image,
    gpu=DEFAULT_GPU,
    timeout=PROBE_TIMEOUT_SECONDS,
    single_use_containers=True,
    max_containers=4,
)
def probe(gpu: str, note: str = "") -> dict:
    entered = time.time()
    with timeline(PROBE_FUNCTION, gpu) as outcome:
        smi = nvidia_smi()
        outcome["ok"] = smi["exit_code"] in (0, None)
    return {
        "requested_gpu": gpu,
        "note": note,
        "entered": entered,
        "returned": time.time(),
        "container_id": os.environ.get("MODAL_TASK_ID"),
        "region": os.environ.get("MODAL_REGION"),
        "cloud": os.environ.get("MODAL_CLOUD_PROVIDER"),
        "nvidia_smi": smi["output"],
    }


@app.function(
    image=base_image,
    gpu=DEFAULT_GPU,
    timeout=PROBE_TIMEOUT_SECONDS,
    single_use_containers=True,
    max_containers=16,
)
def hold(seconds: float) -> dict:
    """Occupy one GPU container for a while so fan-out concurrency can be observed."""
    entered = time.time()
    with timeline("hold", CHEAPEST_PROBE_GPU) as outcome:
        time.sleep(seconds)
        outcome["ok"] = True
    return {
        "entered": entered,
        "left": time.time(),
        "container_id": os.environ.get("MODAL_TASK_ID"),
        "region": os.environ.get("MODAL_REGION"),
        "cloud": os.environ.get("MODAL_CLOUD_PROVIDER"),
    }


def list_images(shards: list[str], limit: int) -> list[Path]:
    paths = []
    for shard in shards:
        paths += sorted((Path(VOLUME_MOUNT) / "images" / shard).glob("*.jpg"))
        if len(paths) >= limit:
            return paths[:limit]
    return paths


def timed_read(paths: list[Path], threads: int, budget_seconds: float) -> tuple[list[bytes], dict]:
    """Read until done or until the time budget is spent (reads already in flight still finish)."""
    started = time.time()

    def read(path):
        if time.time() - started > budget_seconds:
            return None
        read_started = time.time()
        return path.read_bytes(), time.time() - read_started

    with ThreadPoolExecutor(threads) as pool:
        results = [result for result in pool.map(read, paths) if result]
    seconds = time.time() - started
    blobs = [blob for blob, _ in results]
    latencies = sorted(latency for _, latency in results)
    size = sum(map(len, blobs))
    return blobs, {
        "threads": threads,
        "files": len(blobs),
        "megabytes": round(size / MEGABYTE),
        "seconds": round(seconds, 1),
        "files_per_second": round(len(blobs) / seconds, 1),
        "megabytes_per_second": round(size / MEGABYTE / seconds, 1),
        "median_file_ms": round(1000 * latencies[len(latencies) // 2]),
        "p95_file_ms": round(1000 * latencies[int(len(latencies) * 0.95)]),
    }


def report(results: dict, key: str, value) -> None:
    """Keep a partial result visible in the logs even if a later step times out."""
    results[key] = value
    print(f"{key}: {value}", flush=True)


def cpu_decode(blobs: list[bytes], threads: int) -> dict:
    import torch
    from torchvision.io import ImageReadMode, decode_jpeg

    def decode(blob):
        encoded = torch.frombuffer(bytearray(blob), dtype=torch.uint8)
        image = decode_jpeg(encoded, mode=ImageReadMode.RGB)
        return image.shape[1] * image.shape[2]

    torch.set_num_threads(1)
    started = time.time()
    with ThreadPoolExecutor(threads) as pool:
        pixels = list(pool.map(decode, blobs))
    seconds = time.time() - started
    return {
        "threads": threads,
        "images": len(blobs),
        "images_per_second": round(len(blobs) / seconds),
        "mean_megapixels": round(sum(pixels) / len(pixels) / 1e6, 2),
    }


def gpu_decode(blobs: list[bytes]) -> dict:
    import torch
    from torchvision.io import ImageReadMode, decode_jpeg

    encoded = [torch.frombuffer(bytearray(blob), dtype=torch.uint8) for blob in blobs]
    decode_jpeg(encoded[:GPU_DECODE_BATCH], mode=ImageReadMode.RGB, device="cuda")  # nvjpeg warmup
    torch.cuda.synchronize()
    started = time.time()
    for start in range(0, len(encoded), GPU_DECODE_BATCH):
        decode_jpeg(encoded[start : start + GPU_DECODE_BATCH], mode=ImageReadMode.RGB, device="cuda")
    torch.cuda.synchronize()
    return {"batch": GPU_DECODE_BATCH, "images": len(blobs), "images_per_second": round(len(blobs) / (time.time() - started))}


@app.function(
    image=torch_image,
    gpu=DEFAULT_GPU,
    cpu=BENCH_CPU,
    memory=BENCH_MEMORY_MIB,
    volumes=read_only_volumes,
    timeout=BENCH_TIMEOUT_SECONDS,
    max_containers=1,
)
def io_bench(gpu: str, first_shard: int, main_files: int, sweep_files: int, sweep_threads: list[int]) -> dict:
    """Each read pass uses its own shard dirs so it is not served from this container's cache."""
    entered = time.time()
    results = {"entered": entered}
    with timeline("io_bench", gpu) as outcome:
        report(results, "placement", f"{os.environ.get('MODAL_CLOUD_PROVIDER')}/{os.environ.get('MODAL_REGION')}")
        report(results, "gpu", nvidia_smi()["output"])
        shards = [f"{(first_shard + offset) % SHARD_COUNT:02x}" for offset in range(SHARD_COUNT)]
        listing_started = time.time()
        main_paths = list_images(shards, main_files)
        report(results, "listing_seconds", round(time.time() - listing_started, 2))

        large_file = Path(VOLUME_MOUNT) / LARGE_FILE
        _, large_read = timed_read([large_file], 1, MAIN_BUDGET_SECONDS)
        report(results, "one_large_file", large_read)

        blobs, main_read = timed_read(main_paths, MAIN_THREADS, MAIN_BUDGET_SECONDS)
        report(results, "cold_read", main_read)
        _, warm_read = timed_read(main_paths[: len(blobs)], MAIN_THREADS, SWEEP_BUDGET_SECONDS)
        report(results, "warm_reread", warm_read)

        # 10 shards apart: far more than any one pass consumes.
        for index, threads in enumerate(sweep_threads, start=1):
            paths = list_images(shards[10 * index :], sweep_files)
            _, sweep_read = timed_read(paths, threads, SWEEP_BUDGET_SECONDS)
            report(results, f"cold_read_{threads}_threads", sweep_read)

        report(results, "cpu_decode", [cpu_decode(blobs[:200], 1), cpu_decode(blobs[:1000], BENCH_CPU), cpu_decode(blobs[:1000], 2 * BENCH_CPU)])
        if shutil.which("nvidia-smi"):
            report(results, "gpu_decode", gpu_decode(blobs[:2000]))
        outcome["ok"] = True
    return results


@app.function(
    image=base_image,
    gpu=DEFAULT_GPU,
    cpu=BENCH_CPU,
    memory=BENCH_MEMORY_MIB,
    volumes=read_only_volumes,
    timeout=BENCH_TIMEOUT_SECONDS,
    max_containers=1,
)
def spread_bench(first_shard: int, threads_list: list[int]) -> list[dict]:
    """Cold reads interleaved across many shard dirs, to compare against one dir at a time."""
    results = []
    for index, threads in enumerate(threads_list):
        start = first_shard + index * SPREAD_SHARDS
        shards = [f"{(start + offset) % SHARD_COUNT:02x}" for offset in range(SPREAD_SHARDS)]
        # Last files of each dir: io_bench reads from the front, so these are not warm anywhere.
        columns = [sorted((Path(VOLUME_MOUNT) / "images" / shard).glob("*.jpg"))[-SPREAD_FILES_PER_SHARD:] for shard in shards]
        paths = [path for row in zip(*columns) for path in row]
        _, result = timed_read(paths, threads, SWEEP_BUDGET_SECONDS)
        print(result, flush=True)
        results.append(result)
    return results


@app.function(image=gateway_image, scaledown_window=60, max_containers=1)
@modal.concurrent(max_inputs=20)
@modal.asgi_app(requires_proxy_auth=True)
def gateway():
    """HTTP front door for research agents: they hold a proxy token, not a Modal API token."""
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import JSONResponse

    api = FastAPI()
    target = modal.Function.from_name(APP_NAME, PROBE_FUNCTION)

    # "cpu" runs the Function as deployed, so it is only offered when deployed without a GPU.
    allowed = ["cpu"] if CPU_ONLY else PROBE_GPUS

    @api.post("/experiments")
    async def submit(gpu: str, note: str = ""):
        if gpu not in allowed:
            raise HTTPException(400, f"gpu must be one of {allowed}")
        function = target if gpu == "cpu" else target.with_options(gpu=gpu)
        call = await function.spawn.aio(gpu, note)
        return {"call_id": call.object_id}

    @api.get("/experiments/{call_id}")
    async def result(call_id: str):
        call = modal.FunctionCall.from_id(call_id)
        try:
            return await call.get.aio(timeout=0)
        except TimeoutError:
            return JSONResponse({"status": "running"}, status_code=202)

    return api
