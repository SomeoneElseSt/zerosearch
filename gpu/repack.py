"""Repack all 575k images of cityzero-sf into per-GPS-tile tar shards + indexes.

Grouping (local, from sf_image_ids_coords.json): k-d tree — recursively split the
wider lat/lon span at the median until every leaf holds <= TILE_IMAGES images.
Additive only: writes /tiles/tile-<id>.tar, tile-<id>.index.json ({name:[offset,size]})
and /tiles/tiles.json ({tiles: [{id,count,bbox,centroid,parent,tar,index}],
tree: [{id,count,bbox,centroid,parent,children}]}). Never touches /images.
Idempotent: existing index.json skips a tile.

    uv run modal run repack.py                  # full repack, watches live rate
    uv run modal run repack.py --limit 8        # pilot: first 8 tiles only
    uv run modal run repack.py --verify 8       # spot-check members of N tiles
"""

import hashlib
import io
import json
import os
import random
import tarfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import modal

from config import VOLUME_MOUNT, VOLUME_NAME

REGION = "us-east"
COORDS_PATH = "/Users/steve/Documents/Files/code/cityzero/data/sf_geodata/sf_image_ids_coords.json"
TILES_DIR = "tiles"
TILE_IMAGES = 1000
READ_PROCESSES = 64
MAX_CONTAINERS = 12
PROGRESS_EVERY = 20
ALERT_RATE = 1_500  # files/s aggregate; coordinator wants to know below this
SPOT_CHECK_MEMBERS = 100
JPEG_MAGIC = b"\xff\xd8"
MEGABYTE = 1_000_000

app = modal.App("zerosearch-repack")
volume = modal.Volume.from_name(VOLUME_NAME, version=2)
image = modal.Image.debian_slim(python_version="3.12").add_local_python_source("config")
options = {"image": image, "region": REGION, "cpu": 8, "memory": 8192, "timeout": 900}
mounts = {VOLUME_MOUNT: volume}


def volume_path(image_id: str) -> str:
    name = f"{image_id}.jpg"
    return f"images/{hashlib.md5(name.encode()).hexdigest()[:2]}/{name}"


def mount_read(rel: str) -> tuple[str, bytes]:
    return rel, (Path(VOLUME_MOUNT) / rel).read_bytes()


@app.function(volumes=mounts, max_containers=MAX_CONTAINERS, retries=2, **options)
def pack_tile(tile: dict) -> dict:
    started = time.time()
    tiles_dir = Path(VOLUME_MOUNT) / TILES_DIR
    tiles_dir.mkdir(parents=True, exist_ok=True)
    index_path = tiles_dir / f"{tile['id']}.index.json"
    if index_path.exists():
        return {"tile": tile["id"], "skipped": True}
    tar_path = tiles_dir / f"{tile['id']}.tar"

    with ProcessPoolExecutor(READ_PROCESSES) as pool:
        blobs = list(pool.map(mount_read, tile["paths"]))
    read_done = time.time()

    index = {}
    with tarfile.open(tar_path, "w") as tar:
        for rel, blob in blobs:
            info = tarfile.TarInfo(Path(rel).name)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))
            padded = (len(blob) + 511) // 512 * 512
            index[Path(rel).name] = [tar.offset - padded, len(blob)]
    index_path.write_text(json.dumps(index))
    volume.commit()
    return {
        "tile": tile["id"],
        "skipped": False,
        "packed": len(index),
        "megabytes": round(sum(len(blob) for _, blob in blobs) / MEGABYTE),
        "seconds": round(time.time() - started, 1),
        "read_files_per_second": round(len(blobs) / (read_done - started), 1),
    }


@app.function(volumes=mounts, **options)
def verify_counts() -> dict:
    """Sum member counts across every index.json on the volume."""
    indexes = sorted((Path(VOLUME_MOUNT) / TILES_DIR).glob("*.index.json"))
    counts = {path.stem: len(json.loads(path.read_bytes())) for path in indexes}
    return {"tiles": len(counts), "members": sum(counts.values()), "empty": [k for k, v in counts.items() if not v]}


@app.function(volumes=mounts, **options)
def verify_members(samples: list[dict]) -> dict:
    """Byte-compare random shard members against their source images.

    samples: [{tile, name, rel}] — offsets come from each tile's index.json.
    """
    member_blobs = {}
    for tile_id, group in _groupby(samples, "tile").items():
        index = json.loads((Path(VOLUME_MOUNT) / TILES_DIR / f"{tile_id}.index.json").read_bytes())
        fd = os.open(str(Path(VOLUME_MOUNT) / TILES_DIR / f"{tile_id}.tar"), os.O_RDONLY)
        for sample in group:
            offset, size = index[sample["name"]]
            member_blobs[(tile_id, sample["name"])] = os.pread(fd, size, offset)
        os.close(fd)
    with ProcessPoolExecutor(READ_PROCESSES) as pool:
        originals = dict(pool.map(mount_read, [s["rel"] for s in samples]))
    results = [
        {
            "tile": s["tile"],
            "name": s["name"],
            "equal": member_blobs[(s["tile"], s["name"])] == originals[s["rel"]],
        }
        for s in samples
    ]
    return {
        "checked": len(results),
        "equal": sum(r["equal"] for r in results),
        "mismatches": [r for r in results if not r["equal"]][:10],
    }


def _groupby(items: list[dict], key: str) -> dict:
    groups = {}
    for item in items:
        groups.setdefault(item[key], []).append(item)
    return groups


@app.function(volumes=mounts, **options)
def write_manifest(manifest: dict) -> dict:
    path = Path(VOLUME_MOUNT) / TILES_DIR / "tiles.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest))
    volume.commit()
    return {"tiles": len(manifest["tiles"]), "nodes": len(manifest["tree"])}


def build_tree() -> tuple[list[dict], list[dict]]:
    """k-d split: median of the wider span until <= TILE_IMAGES. Returns (tiles, nodes)."""
    coords = json.load(open(COORDS_PATH))["downloaded_ids"]
    points = [(float(c["lat"]), float(c["lon"]), image_id) for image_id, c in coords.items()]
    tiles, nodes = [], []

    def bbox_of(pts):
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        return [min(lats), min(lons), max(lats), max(lons)]

    def centroid_of(pts):
        return [
            round(sum(p[0] for p in pts) / len(pts), 7),
            round(sum(p[1] for p in pts) / len(pts), 7),
        ]

    def split(pts, parent_id):
        bbox, centroid = bbox_of(pts), centroid_of(pts)
        if len(pts) <= TILE_IMAGES:
            tile = {
                "id": f"tile-{len(tiles):04d}",
                "count": len(pts),
                "bbox": bbox,
                "centroid": centroid,
                "parent": parent_id,
                "paths": [volume_path(p[2]) for p in pts],
            }
            tiles.append(tile)
            return tile["id"]
        node = {
            "id": f"node-{len(nodes):04d}",
            "count": len(pts),
            "bbox": bbox,
            "centroid": centroid,
            "parent": parent_id,
            "children": [],
        }
        nodes.append(node)
        axis = 0 if bbox[2] - bbox[0] >= bbox[3] - bbox[1] else 1
        pts = sorted(pts, key=lambda p: p[axis])
        mid = len(pts) // 2
        for half in (pts[:mid], pts[mid:]):
            node["children"].append(split(half, node["id"]))
        return node["id"]

    split(points, None)
    return tiles, nodes


def report(results: list, elapsed: float) -> None:
    packed = [r for r in results if isinstance(r, dict) and not r["skipped"]]
    failures = len(results) - len(packed) - sum(1 for r in results if isinstance(r, dict) and r["skipped"])
    files = sum(r["packed"] for r in packed)
    megabytes = sum(r["megabytes"] for r in packed)
    rate_s = round(files / elapsed)
    worst = min((r["read_files_per_second"] for r in packed), default=0)
    alert = "  <<< ALERT: below 1500 files/s" if rate_s < ALERT_RATE else ""
    print(
        f"progress: {len(results)} tiles ({failures} failures), {files} files, {megabytes} MB, "
        f"{rate_s} files/s, worst read {worst} files/s{alert}",
        flush=True,
    )


def pick_spot_checks(tiles: list[dict], count: int) -> list[dict]:
    """Random members across random packed tiles, with their source paths."""
    rng = random.Random(20261205)
    picks = []
    per_tile = max(1, count // len(tiles) + 1)
    for tile in rng.sample(tiles, min(len(tiles), count // 2 + 1)):
        for rel in rng.sample(tile["paths"], min(per_tile, len(tile["paths"]))):
            picks.append({"tile": tile["id"], "name": Path(rel).name, "rel": rel})
    rng.shuffle(picks)
    return picks[:count]


@app.local_entrypoint()
def main(limit: int = 0, verify: int = 0):
    tiles, nodes = build_tree()
    print(f"{len(tiles)} tiles ({len(nodes)} tree nodes), {sum(t['count'] for t in tiles)} images", flush=True)
    if verify:
        print(verify_members.remote(pick_spot_checks(tiles, verify)), flush=True)
        return
    if limit:
        tiles = tiles[:limit]
    started = time.time()
    results = []
    for result in pack_tile.starmap(((tile,) for tile in tiles), return_exceptions=True):
        results.append(result)
        if len(results) % PROGRESS_EVERY == 0 or len(results) == len(tiles):
            report(results, time.time() - started)
    failures = [r for r in results if not isinstance(r, dict)]
    if failures:
        print(f"FAILURES: {failures[:5]}", flush=True)
        return
    manifest = {
        "tiles": [
            {key: tile[key] for key in ("id", "count", "bbox", "centroid", "parent")}
            | {"tar": f"{TILES_DIR}/{tile['id']}.tar", "index": f"{TILES_DIR}/{tile['id']}.index.json"}
            for tile in tiles
        ],
        "tree": nodes,
    }
    print(write_manifest.remote(manifest), flush=True)
    print("counts:", verify_counts.remote(), flush=True)
    print("members:", verify_members.remote(pick_spot_checks(tiles, SPOT_CHECK_MEMBERS)), flush=True)
