"""Local driver for the deployed `cityzero-transfer` app.

uv run --with modal python transfer/run.py manifest
uv run --with modal python transfer/run.py geodata
uv run --with modal python transfer/run.py start RUN_NAME [--start N] [--limit N]
uv run --with modal python transfer/run.py status RUN_NAME
uv run --with modal python transfer/run.py verify
"""

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

import modal

from app import PROGRESS_DICT_NAME, VOLUME_NAME, app

LOCAL_MANIFEST = Path(__file__).parent / "manifest.tsv.gz"
LOCAL_GEODATA = Path(__file__).resolve().parents[2] / "cityzero" / "data" / "sf_geodata"
GIBIBYTE = 2**30


def remote(function_name):
    return modal.Function.from_name(app.name, function_name)


def build_manifest():
    payload = remote("build_manifest").remote()
    LOCAL_MANIFEST.write_bytes(payload)
    counts, sizes = defaultdict(int), defaultdict(int)
    for line in gzip.decompress(payload).decode().splitlines():
        path, size = line.split("\t")
        top_dir = path.split("/", 1)[0]
        counts[top_dir] += 1
        sizes[top_dir] += int(size)
    for top_dir in counts:
        print(f"{top_dir}: {counts[top_dir]} files, {sizes[top_dir] / GIBIBYTE:.3f} GiB")
    print(f"total: {sum(counts.values())} files, {sum(sizes.values()) / GIBIBYTE:.3f} GiB")


def upload_geodata():
    assert LOCAL_GEODATA.is_dir(), f"missing {LOCAL_GEODATA}"
    with modal.Volume.from_name(VOLUME_NAME, version=2).batch_upload(force=True) as batch:
        batch.put_directory(LOCAL_GEODATA, "/sf_geodata")
    print(f"uploaded {LOCAL_GEODATA} to /sf_geodata")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["manifest", "geodata", "start", "status", "verify"])
    parser.add_argument("run_name", nargs="?")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--chunk-size", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=32)
    args = parser.parse_args()

    if args.command == "manifest":
        return build_manifest()
    if args.command == "geodata":
        return upload_geodata()
    if args.command == "verify":
        return print(json.dumps(remote("verify").remote(), indent=2))
    assert args.run_name, "start and status need a RUN_NAME"
    if args.command == "status":
        progress = modal.Dict.from_name(PROGRESS_DICT_NAME, create_if_missing=True)
        return print(json.dumps(progress.get(args.run_name), indent=2))
    call = remote("transfer").spawn(args.run_name, args.start, args.limit, args.chunk_size, args.threads)
    print(f"spawned {args.run_name}: {call.object_id}")


if __name__ == "__main__":
    main()
