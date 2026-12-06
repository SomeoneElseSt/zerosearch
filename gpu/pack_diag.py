"""Shard-pack vs mirror/cache for the Volume small-file cold-read bottleneck.

Baseline to beat (handoff): 64-128 reader PROCESSES on the plain mount give
265-410 files/s per container; threads do not scale (~6 files/s); SDK read_file
at 64 threads gives ~113 files/s.

  stage_mount : mirror K small files mount -> /tmp, ProcessPool readers
  stage_sdk   : same, ThreadPool readers via Volume.read_file
  pack        : per container, read K small files (processes) -> one tar shard + index on scratch
  load_shard  : cold-read a shard: stream, ranged pread members, untar -> /tmp
  shared_read : N containers stream the SAME shard at once (contention)

    uv run modal run pack_diag.py                 # everything
    uv run modal run pack_diag.py --phase stage   # one phase: stage|pack|load|shared
"""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import modal

from config import VOLUME_MOUNT, VOLUME_NAME

REGION = "us-east"
SCRATCH_VOLUME_NAME = "zerosearch-gpu-probe-scratch"
SCRATCH_MOUNT = "/scratch"
SHARD_DIR = "pack-diag"
COORDS_PATH = "/Users/steve/Documents/Files/code/cityzero/data/sf_geodata/sf_image_ids_coords.json"
FILES_PER_SHARD = 1000
STAGE_FILES = 600
SHARD_COUNT = 4
READ_PROCESSES = 64
SDK_THREADS = 64
RANGE_THREADS = 16
COPY_BUF = 2**20
MEGABYTE = 1_000_000

app = modal.App("zerosearch-pack-diag")
dataset = modal.Volume.from_name(VOLUME_NAME)
scratch = modal.Volume.from_name(SCRATCH_VOLUME_NAME, create_if_missing=True, version=2)
image = modal.Image.debian_slim(python_version="3.12").add_local_python_source("config")
options = {"image": image, "region": REGION, "cpu": 8, "memory": 8192, "timeout": 600}
mounts = {VOLUME_MOUNT: dataset.with_mount_options(read_only=True), SCRATCH_MOUNT: scratch}


def rate(count: int, byte_count: int, seconds: float) -> dict:
    return {
        "files": count,
        "megabytes": round(byte_count / MEGABYTE),
        "seconds": round(seconds, 1),
        "files_per_second": round(count / seconds, 1),
        "megabytes_per_second": round(byte_count / MEGABYTE / seconds, 1),
    }


def mount_read(rel: str) -> tuple[str, bytes]:
    return rel, (Path(VOLUME_MOUNT) / rel).read_bytes()


_sdk_volume = None


def sdk_read(rel: str) -> tuple[str, bytes]:
    global _sdk_volume
    if _sdk_volume is None:
        _sdk_volume = modal.Volume.from_name(VOLUME_NAME)
    return rel, b"".join(_sdk_volume.read_file(rel))


def stage(read_pool, read, out_dir: Path, rel_paths: list[str]) -> dict:
    out_dir.mkdir(exist_ok=True)
    started = time.time()
    written = count = 0
    with read_pool as pool:
        for rel, blob in pool.map(read, rel_paths):
            (out_dir / Path(rel).name).write_bytes(blob)
            written += len(blob)
            count += 1
    return rate(count, written, time.time() - started)


@app.function(volumes=mounts, **options)
def stage_mount(rel_paths: list[str]) -> dict:
    """Naive mirror: cold small-file reads through the mount, to local disk."""
    pool = ProcessPoolExecutor(READ_PROCESSES)
    return {"via": "mount+processes", **stage(pool, mount_read, Path("/tmp/tile-mount"), rel_paths)}


@app.function(volumes=mounts, **options)
def stage_sdk(rel_paths: list[str]) -> dict:
    """Same mirror, but small files come over the Volume SDK instead of the mount."""
    pool = ThreadPoolExecutor(SDK_THREADS)
    return {"via": "sdk+threads", **stage(pool, sdk_read, Path("/tmp/tile-sdk"), rel_paths)}


@app.function(volumes=mounts, **options)
def pack(rel_paths: list[str], shard_index: int) -> dict:
    """Read small files (phase 1), write one tar shard + index to scratch (phase 2)."""
    tar_path = f"{SCRATCH_MOUNT}/{SHARD_DIR}/tile-{shard_index}.tar"
    index_path = f"{SCRATCH_MOUNT}/{SHARD_DIR}/tile-{shard_index}.index.json"
    Path(tar_path).parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    with ProcessPoolExecutor(READ_PROCESSES) as pool:
        blobs = list(pool.map(mount_read, rel_paths))
    read_done = time.time()

    index = {}
    with tarfile.open(tar_path, "w") as tar:
        for rel, blob in blobs:
            info = tarfile.TarInfo(Path(rel).name)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))
            padded = (len(blob) + 511) // 512 * 512
            index[Path(rel).name] = [tar.offset - padded, len(blob)]
    Path(index_path).write_text(json.dumps(index))
    write_done = time.time()
    scratch.commit()
    return {
        "shard": shard_index,
        "packed": len(index),
        "megabytes": round(sum(len(blob) for _, blob in blobs) / MEGABYTE),
        "read_seconds": round(read_done - started, 1),
        "read_files_per_second": round(len(blobs) / (read_done - started), 1),
        "write_seconds": round(write_done - read_done, 1),
        "commit_seconds": round(time.time() - write_done, 1),
    }


def stream_file(path: str) -> int:
    total = 0
    with open(path, "rb", buffering=0) as file:
        while chunk := file.read(8 * COPY_BUF):
            total += len(chunk)
    return total


def pread_member(job: tuple[int, int, int]) -> bytes:
    fd, offset, size = job
    return os.pread(fd, size, offset)


@app.function(volumes=mounts, **options)
def load_shard(shard_index: int) -> dict:
    """Cold-read one packed shard: stream rate, ranged-member rate, untar-to-/tmp rate."""
    scratch.reload()
    tar_path = f"{SCRATCH_MOUNT}/{SHARD_DIR}/tile-{shard_index}.tar"
    index = json.loads(Path(f"{SCRATCH_MOUNT}/{SHARD_DIR}/tile-{shard_index}.index.json").read_bytes())
    results = {"shard": shard_index, "members": len(index)}

    started = time.time()
    streamed = stream_file(tar_path)
    results["stream"] = rate(1, streamed, time.time() - started)

    scratch.reload()  # second pass must not come from this container's page cache
    started = time.time()
    with open(tar_path, "rb") as file:
        jobs = [(file.fileno(), offset, size) for offset, size in index.values()]
        with ProcessPoolExecutor(RANGE_THREADS) as pool:
            members_blobs = pool.map(pread_member, jobs)
        first = next(iter(members_blobs))
        results["first_member_jpeg"] = first[:2] == b"\xff\xd8"
        total = sum(len(blob) for blob in members_blobs)
    results["ranged_members"] = rate(len(jobs), total, time.time() - started)

    out_dir = Path(f"/tmp/tile-{shard_index}")
    out_dir.mkdir(exist_ok=True)
    started = time.time()
    subprocess.run(["tar", "-xf", tar_path, "-C", out_dir], check=True)
    results["untar_to_local"] = rate(len(list(out_dir.iterdir())), streamed, time.time() - started)
    return results


@app.function(volumes=mounts, **options)
def shared_read(member: int, shard_index: int) -> dict:
    """Every container streams the same shard file at the same time."""
    scratch.reload()
    tar_path = f"{SCRATCH_MOUNT}/{SHARD_DIR}/tile-{shard_index}.tar"
    started = time.time()
    size = stream_file(tar_path)
    return {"member": member, "started": started, "ended": time.time(), "megabytes": round(size / MEGABYTE)}


def volume_path(image_id: str) -> str:
    name = f"{image_id}.jpg"
    return f"images/{hashlib.md5(name.encode()).hexdigest()[:2]}/{name}"


def sample_groups() -> list[list[str]]:
    coords = json.load(open(COORDS_PATH))["downloaded_ids"]
    ids = list(coords)[: FILES_PER_SHARD * SHARD_COUNT]
    return [
        [volume_path(image_id) for image_id in ids[i : i + FILES_PER_SHARD]]
        for i in range(0, len(ids), FILES_PER_SHARD)
    ]


def show(name: str, call) -> dict:
    try:
        result = call()
        print(f"{name}: {json.dumps(result)}", flush=True)
        return result
    except Exception as error:
        print(f"{name}: FAILED {type(error).__name__}: {error}"[:400], flush=True)
        return {}


@app.local_entrypoint()
def main(phase: str = "all"):
    groups = sample_groups()
    if phase in ("all", "stage"):
        stage_paths = groups[0][:STAGE_FILES]
        calls = {"stage_mount": stage_mount.spawn(stage_paths), "stage_sdk": stage_sdk.spawn(stage_paths)}
        for name, call in calls.items():
            show(name, lambda: call.get(timeout=600))
    if phase in ("all", "pack"):
        calls = [pack.spawn(group, index) for index, group in enumerate(groups)]
        for index, call in enumerate(calls):
            show(f"pack_{index}", lambda: call.get(timeout=600))
    if phase in ("all", "load"):
        calls = [load_shard.spawn(index) for index in range(SHARD_COUNT)]
        for index, call in enumerate(calls):
            show(f"load_{index}", lambda: call.get(timeout=600))
    if phase in ("all", "shared"):
        calls = [shared_read.spawn(member, 0) for member in range(SHARD_COUNT)]
        results = [show(f"shared_{member}", lambda: call.get(timeout=600)) for member, call in enumerate(calls)]
        if all(results):
            window = max(r["ended"] for r in results) - min(r["started"] for r in results)
            total = sum(r["megabytes"] for r in results)
            per_container = [round(r["megabytes"] / (r["ended"] - r["started"])) for r in results]
            show("shared_summary", lambda: {"window_s": round(window, 1),
                                          "aggregate_mb_s": round(total / window),
                                          "per_container_mb_s": per_container})
