"""Copy the cityzero dataset from Azure Files into the Modal Volume v2 `cityzero-sf`.

Deploy:   uv run --with modal modal deploy transfer/app.py
Drive:    uv run --with modal python transfer/run.py --help
"""

import gzip
import hashlib
import os
import threading
import time
import xml.etree.ElementTree as ElementTree
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import modal

SHARE_URL = "https://cityzerobackup.file.core.windows.net/cityzeroshare"
SHARE_ROOT = "cityzeroshare"
COPY_DIRS = ["images", "coordinates", "image_boxes", "snapshots", "colmap_db_schemas"]
SHARDED_DIR = "images"
SHARD_PREFIX_LENGTH = 2
VOLUME_NAME = "cityzero-sf"
MOUNT = Path("/vol")
MANIFEST_PATH = MOUNT / "_transfer" / "manifest.tsv.gz"
PROGRESS_DICT_NAME = "cityzero-transfer-progress"
REGION = "us-east"
MAX_CONTAINERS = int(os.environ.get("TRANSFER_MAX_CONTAINERS", "150"))
LIST_PAGE_SIZE = 5000
LIST_THREADS = 16
HTTP_TIMEOUT_SECONDS = 60
HTTP_RETRIES = 8
RETRIED_STATUSES = [408, 429, 500, 502, 503, 504]
REPORT_INTERVAL_SECONDS = 15
DAY_SECONDS = 86400
MEGABYTE = 1_000_000
STREAM_THRESHOLD_BYTES = 16 * 2**20
STREAM_BLOCK_BYTES = 8 * 2**20

app = modal.App("cityzero-transfer")
volume = modal.Volume.from_name(VOLUME_NAME, version=2)
secret = modal.Secret.from_name("cityzero-azure")
image = modal.Image.debian_slim().uv_pip_install("requests")

with image.imports():
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

thread_state = threading.local()


def destination_for(source_path):
    top_dir, _, rest = source_path.partition("/")
    if top_dir != SHARDED_DIR:
        return source_path
    name = rest.rsplit("/", 1)[-1]
    shard = hashlib.md5(name.encode()).hexdigest()[:SHARD_PREFIX_LENGTH]
    return f"{top_dir}/{shard}/{rest}"


def has_size(path, size):
    return path.is_file() and path.stat().st_size == size


def session():
    if hasattr(thread_state, "session"):
        return thread_state.session
    retry = Retry(
        total=HTTP_RETRIES,
        backoff_factor=0.5,
        backoff_jitter=0.5,
        status_forcelist=RETRIED_STATUSES,
        raise_on_status=False,
    )
    thread_state.session = requests.Session()
    thread_state.session.mount("https://", HTTPAdapter(max_retries=retry))
    return thread_state.session


def azure_get(relative_path, extra_query="", stream=False):
    url = f"{SHARE_URL}/{quote(f'{SHARE_ROOT}/{relative_path}')}?{os.environ['AZURE_SAS']}{extra_query}"
    return session().get(url, timeout=HTTP_TIMEOUT_SECONDS, stream=stream)


def list_directory(directory):
    """Return (files as (path, size), subdirectory paths) for one Azure directory."""
    files, subdirectories, marker = [], [], ""
    while True:
        query = f"&restype=directory&comp=list&maxresults={LIST_PAGE_SIZE}&marker={quote(marker)}"
        response = azure_get(directory, query)
        assert response.ok, f"listing {directory} failed: HTTP {response.status_code}"
        root = ElementTree.fromstring(response.content)
        for entry in root.find("Entries"):
            path = f"{directory}/{entry.findtext('Name')}"
            if entry.tag == "Directory":
                subdirectories.append(path)
                continue
            files.append((path, int(entry.findtext("Properties/Content-Length"))))
        marker = root.findtext("NextMarker") or ""
        if not marker:
            return files, subdirectories


def read_manifest():
    lines = gzip.decompress(MANIFEST_PATH.read_bytes()).decode().splitlines()
    return [(path, int(size)) for path, size in (line.split("\t") for line in lines)]


@app.function(image=image, secrets=[secret], volumes={MOUNT: volume}, region=REGION, timeout=3600)
def build_manifest():
    started = time.time()
    entries, pending = [], list(COPY_DIRS)
    with ThreadPoolExecutor(LIST_THREADS) as pool:
        while pending:
            results = list(pool.map(list_directory, pending))
            entries += [entry for files, _ in results for entry in files]
            pending = [path for _, subdirectories in results for path in subdirectories]
    entries.sort()
    payload = gzip.compress("".join(f"{path}\t{size}\n" for path, size in entries).encode())
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_bytes(payload)
    volume.commit()
    print(f"listed {len(entries)} files in {time.time() - started:.0f}s")
    return payload


def write_response(response, destination, stream):
    if stream:
        with destination.open("wb") as file:
            for block in response.iter_content(STREAM_BLOCK_BYTES):
                file.write(block)
        return
    destination.write_bytes(response.content)


def copy_file(entry):
    source_path, size = entry
    destination = MOUNT / destination_for(source_path)
    if has_size(destination, size):
        return "skipped", 0, source_path
    stream = size > STREAM_THRESHOLD_BYTES
    response = azure_get(source_path, stream=stream)
    if not response.ok:
        return "failed", 0, f"{source_path}: HTTP {response.status_code}"
    write_response(response, destination, stream)
    written = destination.stat().st_size
    if written != size:
        return "failed", 0, f"{source_path}: wrote {written} bytes, expected {size}"
    return "copied", size, source_path


@app.function(
    image=image,
    secrets=[secret],
    volumes={MOUNT: volume},
    region=REGION,
    cpu=2,
    memory=2048,
    timeout=3600,
    retries=3,
    max_containers=MAX_CONTAINERS,
)
def copy_chunk(entries, threads):
    started = time.time()
    # Refresh the mount before the skip check. Known gap: even with this, a resume pass on 2026-12-05
    # re-copied about 40k files already present (mostly whole chunks). Harmless but costs egress; cause unknown.
    volume.reload()
    for parent in {(MOUNT / destination_for(path)).parent for path, _ in entries}:
        parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(copy_file, entries))
    copied_at = time.time()
    volume.commit()
    return {
        "copied": sum(status == "copied" for status, _, _ in results),
        "skipped": sum(status == "skipped" for status, _, _ in results),
        "failures": [detail for status, _, detail in results if status == "failed"],
        "bytes": sum(size for _, size, _ in results),
        "copy_seconds": copied_at - started,
        "commit_seconds": time.time() - copied_at,
    }


def summarize(totals, started, first_result_at):
    elapsed = time.time() - started
    finished_chunks = max(totals["chunks_done"], 1)
    return {
        **{key: value for key, value in totals.items() if key not in ("copy_seconds", "commit_seconds")},
        "elapsed_seconds": round(elapsed),
        "startup_seconds": round(first_result_at - started),
        "files_per_second": round((totals["copied"] + totals["skipped"]) / elapsed, 1),
        "megabytes_per_second": round(totals["bytes"] / MEGABYTE / elapsed, 1),
        "average_chunk_copy_seconds": round(totals["copy_seconds"] / finished_chunks, 1),
        "average_chunk_commit_seconds": round(totals["commit_seconds"] / finished_chunks, 1),
    }


@app.function(image=image, volumes={MOUNT: volume}, region=REGION, timeout=DAY_SECONDS, memory=2048)
def transfer(run_name, start, limit, chunk_size, threads):
    """Fan manifest entries [start, start+limit) out to copy_chunk. limit=0 means to the end."""
    volume.reload()
    manifest = read_manifest()
    entries = manifest[start : start + limit] if limit else manifest[start:]
    chunks = [entries[i : i + chunk_size] for i in range(0, len(entries), chunk_size)]
    progress = modal.Dict.from_name(PROGRESS_DICT_NAME, create_if_missing=True)
    totals = dict.fromkeys(["chunks_done", "chunks_crashed", "copied", "skipped", "bytes", "copy_seconds", "commit_seconds"], 0)
    totals.update(chunks_total=len(chunks), files_total=len(entries), failed=0, errors=[])
    started = time.time()
    first_result_at, reported_at = 0, 0
    results = copy_chunk.map(chunks, kwargs={"threads": threads}, order_outputs=False, return_exceptions=True)
    for result in results:
        first_result_at = first_result_at or time.time()
        if isinstance(result, BaseException):
            totals["chunks_crashed"] += 1
            totals["errors"] = (totals["errors"] + [repr(result)[:300]])[-5:]
            continue
        totals["chunks_done"] += 1
        totals["failed"] += len(result["failures"])
        totals["errors"] = (totals["errors"] + result["failures"])[-5:]
        for key in ("copied", "skipped", "bytes", "copy_seconds", "commit_seconds"):
            totals[key] += result[key]
        if time.time() - reported_at < REPORT_INTERVAL_SECONDS:
            continue
        reported_at = time.time()
        progress[run_name] = summarize(totals, started, first_result_at)
        print(progress[run_name])
    summary = {**summarize(totals, started, first_result_at or time.time()), "finished": True}
    progress[run_name] = summary
    print(summary)
    return summary


@app.function(image=image, volumes={MOUNT: volume}, region=REGION, timeout=3600, max_containers=100)
def scan_directory(directory):
    """Return {volume-relative path: size} for the files directly inside one volume directory."""
    volume.reload()
    path = MOUNT / directory
    if not path.is_dir():
        return {}
    with os.scandir(path) as entries:
        files = [entry for entry in entries if entry.is_file()]
    with ThreadPoolExecutor(LIST_THREADS * 2) as pool:
        sizes = list(pool.map(lambda entry: entry.stat().st_size, files))
    return {f"{directory}/{entry.name}": size for entry, size in zip(files, sizes)}


@app.function(image=image, volumes={MOUNT: volume}, region=REGION, timeout=3600, memory=4096)
def verify():
    volume.reload()
    expected = {destination_for(path): size for path, size in read_manifest()}
    directories = sorted({path.rsplit("/", 1)[0] for path in expected})
    actual = {}
    for found in scan_directory.map(directories, order_outputs=False):
        actual.update(found)
    report = {}
    for top_dir in COPY_DIRS:
        wanted = {path: size for path, size in expected.items() if path.startswith(f"{top_dir}/")}
        present = {path: size for path, size in actual.items() if path.startswith(f"{top_dir}/")}
        report[top_dir] = {
            "manifest_files": len(wanted),
            "volume_files": len(present),
            "manifest_bytes": sum(wanted.values()),
            "volume_bytes": sum(present.values()),
            "manifest_jpgs": sum(path.endswith(".jpg") for path in wanted),
            "volume_jpgs": sum(path.endswith(".jpg") for path in present),
            "missing": sum(path not in present for path in wanted),
            "size_mismatch": sum(path in present and present[path] != size for path, size in wanted.items()),
            "unexpected": sum(path not in wanted for path in present),
        }
    return report
