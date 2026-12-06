"""Why are cold small-file reads from cityzero-sf slow, and what is fast instead?

    uv run modal run io_diag.py        # ephemeral app, CPU containers in us-east
"""

import os
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import modal

from config import VOLUME_MOUNT, VOLUME_NAME

REGION = "us-east"
SCRATCH_VOLUME_NAME = "zerosearch-gpu-probe-scratch"
SCRATCH_MOUNT = "/scratch"
BUDGET_SECONDS = 30
BREAKDOWN_FILES = 40
SDK_THREADS = 64
PROCESS_COUNTS = [16, 64, 128]
FILES_PER_SHARD = 300
SHARDS_PER_PASS = 8
FLEET_SIZE = 8
FLEET_PROCESSES = 64
# 1 file for a single stream, 4 for threads, 4 for processes, 1 per fleet container
BIG_FILE_COUNT = 9 + FLEET_SIZE
BIG_FILE_MIB = 300
CHUNK_BYTES = 8 * 2**20
MEGABYTE = 1_000_000

app = modal.App("zerosearch-gpu-io-diag")
dataset = modal.Volume.from_name(VOLUME_NAME)
scratch = modal.Volume.from_name(SCRATCH_VOLUME_NAME, create_if_missing=True, version=2)
image = modal.Image.debian_slim(python_version="3.12").add_local_python_source("config")
options = {"image": image, "region": REGION, "cpu": 8, "memory": 8192, "timeout": 300}
mounts = {VOLUME_MOUNT: dataset.with_mount_options(read_only=True), SCRATCH_MOUNT: scratch}


def sample_paths(first_shard: int, shard_count: int, first_file: int) -> list[Path]:
    """`first_file` selects a slice of each dir that no earlier pass has read."""
    paths = []
    for shard in range(first_shard, first_shard + shard_count):
        files = sorted((Path(VOLUME_MOUNT) / "images" / f"{shard % 256:02x}").glob("*.jpg"))
        paths += files[first_file : first_file + FILES_PER_SHARD]
    return paths


def rate(sizes: list[int], seconds: float) -> dict:
    return {
        "files": len(sizes),
        "seconds": round(seconds, 1),
        "files_per_second": round(len(sizes) / seconds, 1),
        "megabytes_per_second": round(sum(sizes) / MEGABYTE / seconds, 1),
    }


def run_pool(pool, read, paths, wave: int) -> dict:
    """Submit one wave at a time so the pass stops close to the time budget."""
    started, sizes = time.time(), []
    for start in range(0, len(paths), wave):
        if time.time() - started > BUDGET_SECONDS:
            break
        sizes += pool.map(read, paths[start : start + wave])
    return rate(sizes, time.time() - started)


def stream(path) -> int:
    total = 0
    with open(path, "rb", buffering=0) as file:
        while chunk := file.read(CHUNK_BYTES):
            total += len(chunk)
    return total


def big_path(index: int) -> str:
    return f"{SCRATCH_MOUNT}/big-{index}.bin"


@app.function(volumes=mounts, **options)
def operation_breakdown() -> dict:
    """Median milliseconds for each syscall of a cold single-threaded read."""
    timings = {"stat": [], "open": [], "read": []}
    for path in sample_paths(0xC0, 1, 1200)[:BREAKDOWN_FILES]:
        marks = [time.time()]
        os.stat(path)
        marks.append(time.time())
        handle = os.open(path, os.O_RDONLY)
        marks.append(time.time())
        while os.read(handle, CHUNK_BYTES):
            pass
        marks.append(time.time())
        os.close(handle)
        for index, name in enumerate(timings):
            timings[name].append(marks[index + 1] - marks[index])
    return {name: round(1000 * sorted(values)[len(values) // 2], 1) for name, values in timings.items()}


@app.function(volumes=mounts, **options)
def process_reads(processes: int, first_shard: int, first_file: int) -> dict:
    paths = sample_paths(first_shard, SHARDS_PER_PASS, first_file)
    with ProcessPoolExecutor(processes) as pool:
        return {"processes": processes, **run_pool(pool, stream, paths, 4 * processes)}


@app.function(volumes=mounts, **options)
def sdk_reads() -> dict:
    """Bypass the mount: fetch the same kind of files through the Volume API."""
    paths = [str(path.relative_to(VOLUME_MOUNT)) for path in sample_paths(0xD0, SHARDS_PER_PASS, 600)]
    volume = modal.Volume.from_name(VOLUME_NAME)

    def read(path):
        return sum(len(chunk) for chunk in volume.read_file(path))

    with ThreadPoolExecutor(SDK_THREADS) as pool:
        return run_pool(pool, read, paths, 4 * SDK_THREADS)


@app.function(volumes=mounts, **options)
def write_big_files() -> dict:
    """Every chunk is fresh random data, so nothing can be deduplicated or served from cache."""
    started = time.time()
    for index in range(BIG_FILE_COUNT):
        with open(big_path(index), "wb") as file:
            for _ in range(BIG_FILE_MIB * 2**20 // CHUNK_BYTES):
                file.write(os.urandom(CHUNK_BYTES))
    written_at = time.time()
    scratch.commit()
    return {
        "megabytes": round(BIG_FILE_COUNT * BIG_FILE_MIB * 2**20 / MEGABYTE),
        "write_seconds": round(written_at - started, 1),
        "commit_seconds": round(time.time() - written_at, 1),
    }


def timed_streams(pool_class, indexes) -> dict:
    started = time.time()
    with pool_class(len(indexes)) as pool:
        sizes = list(pool.map(stream, [big_path(index) for index in indexes]))
    return rate(sizes, time.time() - started)


@app.function(volumes=mounts, **options)
def read_big_files() -> dict:
    scratch.reload()
    return {
        "one_stream": timed_streams(ThreadPoolExecutor, [0]),
        "4_threads": timed_streams(ThreadPoolExecutor, [1, 2, 3, 4]),
        "4_processes": timed_streams(ProcessPoolExecutor, [5, 6, 7, 8]),
    }


@app.function(volumes=mounts, **options)
def fleet_big_read(member: int) -> dict:
    scratch.reload()
    started = time.time()
    size = stream(big_path(9 + member))
    return {"started": started, "ended": time.time(), "bytes": size}


@app.function(volumes=mounts, **options)
def fleet_small_read(member: int) -> dict:
    paths = sample_paths(0x40 + member * SHARDS_PER_PASS, SHARDS_PER_PASS, 900)
    with ProcessPoolExecutor(FLEET_PROCESSES) as pool:
        return run_pool(pool, stream, paths, 4 * FLEET_PROCESSES)


def show(name: str, call) -> None:
    try:  # one failed experiment must not hide the others
        print(f"{name}: {call()}", flush=True)
    except Exception as error:
        print(f"{name}: FAILED {type(error).__name__}: {error}"[:400], flush=True)


def fleet_big_summary() -> dict:
    results = list(fleet_big_read.map(range(FLEET_SIZE)))
    window = max(r["ended"] for r in results) - min(r["started"] for r in results)
    return {
        "containers": FLEET_SIZE,
        "per_container_megabytes_per_second": [round(r["bytes"] / MEGABYTE / (r["ended"] - r["started"])) for r in results],
        "aggregate_megabytes_per_second": round(sum(r["bytes"] for r in results) / MEGABYTE / window),
    }


def fleet_small_summary() -> dict:
    results = list(fleet_small_read.map(range(FLEET_SIZE)))
    return {
        "containers": FLEET_SIZE,
        "per_container_files_per_second": [r["files_per_second"] for r in results],
        "sum_files_per_second": round(sum(r["files_per_second"] for r in results)),
    }


@app.local_entrypoint()
def main():
    show("write_big_files", write_big_files.remote)
    calls = {"operation_breakdown_ms": operation_breakdown.spawn(), "sdk_reads": sdk_reads.spawn()}
    for index, processes in enumerate(PROCESS_COUNTS):
        calls[f"processes_{processes}"] = process_reads.spawn(processes, 0xA0 + index * SHARDS_PER_PASS, 600)
    calls["big_files_one_container"] = read_big_files.spawn()
    for name, call in calls.items():
        show(name, lambda: call.get(timeout=300))
    show("fleet_big_files", fleet_big_summary)
    show("fleet_small_files", fleet_small_summary)
