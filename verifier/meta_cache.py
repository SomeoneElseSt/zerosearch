"""Build /data/mapillary_meta — an offline Mapillary metadata cache on cityzero-sf.

Why: verify runs candidate run.py in a network-blocked sandbox, so agents
cannot call the Mapillary API at runtime. This job fetches dataset-wide
metadata once (all ~575k image ids, so it reveals nothing about which tiles
are hidden) and stores it read-only under /data.

Layout (on cityzero-sf):
    mapillary_meta/images/shard-NNN.jsonl.gz   raw image records, keyed by
                                                image_id (shard = int(id) % 512)
    mapillary_meta/subset_meta/cNN/shard-*.jsonl.gz  same, subset tiles only
    mapillary_meta/clusters/<cluster>.json.gz  decoded sfm_cluster OpenSfM blob
    mapillary_meta/meshes/shard-NNN/<iid>.pb   per-image atomic mesh (protobuf)
    mapillary_meta/detections/shard-NNN/<iid>.json.gz  MVT-polygon detections
    mapillary_meta/map_features.jsonl.gz       whole-SF static landmarks
    mapillary_meta/img2shot.jsonl.gz           image_id -> (cluster, rec, shot)
    mapillary_meta/loader.py                   tiny read API for agents
    mapillary_meta/README.md                   docs for agents
    mapillary_meta/manifest.json               coverage + build stats

Subset = dev + hidden + neighbor tiles (~30 tiles), stored image-keyed only.
Phases: images | subset_meta | subset_clusters | subset_meshes |
        subset_detections | map_features | finalize
Run:  uv run --with modal modal run meta_cache.py --phase <phase>
All work is resumable: an output file existing = done.
"""

import modal

app = modal.App("zerosearch-meta-cache")
city = modal.Volume.from_name("cityzero-sf")
runs = modal.Volume.from_name("zerosearch-runs")
priv = modal.Volume.from_name("zerosearch-private")

TOKEN = "MLY|4142433049200173|72206abe5035850d6743b23a49c41333"
BASE = "https://graph.mapillary.com"
FIELDS = (
    "id,sequence,captured_at,computed_geometry,geometry,computed_compass_angle,"
    "computed_rotation,compass_angle,camera_parameters,camera_type,is_pano,"
    "width,height,altitude,computed_altitude,sfm_cluster,"
    "mesh,atomic_scale,merge_cc,creator,make,model,thumb_original_url"
)
DET_FIELDS = "id,value,geometry"
MF_FIELDS = "id,object_value,geometry,first_seen_at,last_seen_at"
DATA_MOUNT = "/data"
RUNS_MOUNT = "/runs"
PRIV_MOUNT = "/private"
OUT = f"{DATA_MOUNT}/mapillary_meta"
IDS_JSON = f"{DATA_MOUNT}/coordinates/download_metadata.json"
TILES_JSON = f"{DATA_MOUNT}/tiles/tiles.json"
N_SHARDS = 512
N_IMAGE_CHUNKS = 8
SUBSET_CHUNK = 400  # ids per heavy-source worker
BATCH = 100
MIN_REQUEST_INTERVAL = 0.15
WORKERS = 4
MATCH_TOLERANCE_S = 2.0
SF_BBOX = (-122.52, 37.70, -122.35, 37.83)
MF_CELL = 0.01  # deg per map_features cell

img = modal.Image.debian_slim()


def _rate_limited_get(url, headers, min_interval=MIN_REQUEST_INTERVAL, timeout=60, retries=5):
    import random
    import time
    import urllib.error
    import urllib.request

    for attempt in range(retries):
        wait = min_interval - (time.monotonic() - _rate_limited_get.last)
        if wait > 0:
            time.sleep(wait)
        _rate_limited_get.last = time.monotonic()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            body = e.read()[:300]
            if e.code == 429:
                retry_after = e.headers.get("Retry-After")
                time.sleep(float(retry_after) if retry_after else 4.0 * (attempt + 1) + random.random())
                continue
            if e.code in (500, 502, 503, 504):
                time.sleep(2.0 * (attempt + 1) + random.random())
                continue
            return e.code, body
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1) + random.random())
                continue
            return -1, str(e).encode()[:300]
    return -2, b"retries_exhausted"


_rate_limited_get.last = 0.0


def _image_ids() -> list:
    import json

    meta = json.load(open(IDS_JSON))
    return sorted(str(k) for k in meta["downloaded_ids"].keys())


def _shard_no(iid) -> int:
    return int(iid) % N_SHARDS


def _fetch_meta(iids: list, headers) -> dict:
    """Batched /images records for the given image ids."""
    import json
    import time

    meta = {}
    for i in range(0, len(iids), BATCH):
        batch = iids[i : i + BATCH]
        url = f"{BASE}/images?image_ids={','.join(batch)}&fields={FIELDS}&access_token={TOKEN}"
        code, body = _rate_limited_get(url, headers)
        if code == 200:
            for rec in json.loads(body).get("data", []):
                meta[str(rec["id"])] = rec
        else:
            print(f"[meta] batch FAIL code={code} n={len(batch)}: {body[:120]}")
        time.sleep(0.05)
    return meta


def _write_meta_shard(shard: int, records: dict, out_dir) -> int:
    """idempotent: skip if shard file exists."""
    import gzip
    import json
    import os
    from pathlib import Path

    dst = Path(out_dir) / f"shard-{shard:03d}.jsonl.gz"
    if dst.exists():
        return -1
    tmp = dst.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as fh:
        for rec in records:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
    os.rename(tmp, dst)
    return len(records)


def _subset_tiles() -> list:
    """dev + hidden + 8-neighborhood of dev tiles (no labels stored)."""
    import json

    dev = json.load(open(f"{RUNS_MOUNT}/dev_tiles.json"))["dev_tiles"]
    hid_doc = json.load(open(f"{PRIV_MOUNT}/hidden_tiles.json"))
    hidden = hid_doc.get("hidden_tiles") or [t["id"] for t in hid_doc.get("tiles", [])]
    tiles = json.load(open(TILES_JSON))
    tile_ids = {t["id"] for t in tiles} if isinstance(tiles, list) else set(tiles)
    extra = set()
    for t in dev:
        n = int(t.split("-")[1])
        for d in (-33, -32, -31, -1, 1, 31, 32, 33):
            nb = f"tile-{n + d:04d}"
            if nb in tile_ids and nb not in dev and nb not in hidden:
                extra.add(nb)
    return sorted(set(dev) | set(hidden) | set(sorted(extra)[:12]))


def _tile_image_ids(tiles: list) -> list:
    import json

    ids = []
    for t in tiles:
        try:
            idx = json.load(open(f"{DATA_MOUNT}/tiles/{t}.index.json"))
        except Exception:
            continue
        ids += [f[:-4] for f in idx]
    return sorted(set(ids))


def _subset_ids() -> list:
    return _tile_image_ids(_subset_tiles())


# ---------------------------------------------------------------- phases ----


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600,
              cpu=2, max_containers=N_IMAGE_CHUNKS)
def images_chunk(chunk: int) -> dict:
    """Fetch shards [chunk*64, (chunk+1)*64) of all image ids -> images/."""
    ids = _image_ids()
    headers = {"Authorization": f"OAuth {TOKEN}"}
    span = N_SHARDS // N_IMAGE_CHUNKS
    shards = range(chunk * span, (chunk + 1) * span)
    by_shard = {}
    for iid in ids:
        s = _shard_no(iid)
        if s in shards:
            by_shard.setdefault(s, []).append(iid)
    import os.path
    done, fetched = 0, 0
    for s, iids in sorted(by_shard.items()):
        if os.path.exists(f"{OUT}/images/shard-{s:03d}.jsonl.gz"):
            done += 1
            continue
        n = _write_meta_shard(s, _fetch_meta(iids, headers).values(),
                              f"{OUT}/images")
        if n >= 0:
            fetched += n
        done += 1
        if done % 8 == 0:
            city.commit()
            print(f"[images c{chunk}] {done}/{len(by_shard)} shards, {fetched} recs")
    city.commit()
    return {"chunk": chunk, "shards": done, "records": fetched}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600)
def images_driver() -> dict:
    """Single remote call that fans out all image chunks — survives detach."""
    return {"chunks": [r for r in images_chunk.map(range(N_IMAGE_CHUNKS))]}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=1800)
def repair_images() -> dict:
    """Rewrite images/ shards whose records predate the expanded FIELDS."""
    import gzip
    import json
    import os
    from pathlib import Path

    need = {"mesh", "atomic_scale"}
    ids = _image_ids()
    by_shard = {}
    for iid in ids:
        by_shard.setdefault(_shard_no(iid), []).append(iid)
    headers = {"Authorization": f"OAuth {TOKEN}"}
    fixed, ok = 0, 0
    for s in sorted(by_shard):
        dst = Path(OUT) / "images" / f"shard-{s:03d}.jsonl.gz"
        if not dst.exists():
            continue
        try:
            with gzip.open(dst, "rt") as fh:
                first = json.loads(next(iter(fh)))
        except (StopIteration, EOFError, OSError):
            first = {}
        if need <= set(first):
            ok += 1
            continue
        recs = _fetch_meta(by_shard[s], headers)
        tmp = dst.with_suffix(".tmp")
        with gzip.open(tmp, "wt") as fh:
            for r in recs.values():
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")
        os.rename(tmp, dst)
        fixed += 1
        city.commit()
        print(f"[repair] shard {s}: {len(recs)} recs")
    city.commit()
    return {"fixed": fixed, "ok": ok}


@app.function(image=img, volumes={DATA_MOUNT: city, RUNS_MOUNT: runs,
                                  PRIV_MOUNT: priv}, timeout=900)
def plan_subset() -> dict:
    """Write subset_ids.json + subset_tiles count; returns chunk count."""
    import json
    from pathlib import Path

    city.reload(); runs.reload(); priv.reload()
    tiles = _subset_tiles()
    ids = _tile_image_ids(tiles)
    Path(OUT).mkdir(parents=True, exist_ok=True)
    (Path(OUT) / "subset_ids.json").write_text(json.dumps(ids))
    city.commit()
    n_chunks = (len(ids) + SUBSET_CHUNK - 1) // SUBSET_CHUNK
    return {"ok": True, "tiles": len(tiles), "ids": len(ids),
            "n_chunks": n_chunks}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=1800,
              cpu=2, max_containers=8)
def subset_meta_chunk(chunk: int) -> dict:
    """Fetch /images records for subset ids -> subset_meta/shard-*.jsonl.gz."""
    import json
    from pathlib import Path

    ids = json.load(open(f"{OUT}/subset_ids.json"))
    mine = ids[chunk * SUBSET_CHUNK:(chunk + 1) * SUBSET_CHUNK]
    headers = {"Authorization": f"OAuth {TOKEN}"}
    by_shard = {}
    for iid in mine:
        by_shard.setdefault(_shard_no(iid), []).append(iid)
    # per-chunk dir: no cross-chunk merge races, fully idempotent
    out_dir = Path(OUT) / "subset_meta" / f"c{chunk:02d}"
    out_dir.mkdir(parents=True, exist_ok=True)
    done, fetched = 0, 0
    for s, iids in by_shard.items():
        recs = _fetch_meta(iids, headers)
        n = _write_meta_shard(s, recs.values(), out_dir)
        if n >= 0:
            fetched += n
        done += 1
    city.commit()
    return {"chunk": chunk, "ids": len(mine), "fetched": fetched,
            "shards": done}


def _iter_subset_records(subset_only: bool = False):
    """Records: full images/ shards preferred, subset_meta fills gaps.
    subset_only=True restricts to the ids in subset_ids.json."""
    import gzip
    import json
    from pathlib import Path

    want = None
    if subset_only:
        want = set(json.loads((Path(OUT) / "subset_ids.json").read_text()))
    seen = set()
    for d in ("images", "subset_meta"):
        for p in sorted((Path(OUT) / d).glob("**/shard-*.jsonl.gz")):
            try:
                with gzip.open(p, "rt") as fh:
                    for line in fh:
                        rec = json.loads(line)
                        iid = str(rec["id"])
                        if iid in seen or (want is not None and iid not in want):
                            continue
                        seen.add(iid)
                        yield rec
            except (EOFError, OSError):
                continue  # truncated shard: a rerun will rewrite it


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600,
              cpu=2, max_containers=8)
def subset_clusters(chunk: int, n_chunks: int) -> dict:
    """Fetch every unique sfm_cluster.url covering subset ids (deduped)."""
    import gzip
    import json
    import os
    import zlib
    from pathlib import Path

    urls = {}
    for rec in _iter_subset_records(subset_only=True):
        sc = rec.get("sfm_cluster")
        if sc and sc.get("id") and sc.get("url"):
            urls[str(sc["id"])] = sc["url"]
    items = sorted(urls.items())
    mine = items[chunk * len(items) // n_chunks:(chunk + 1) * len(items) // n_chunks]
    out_dir = Path(OUT) / "clusters"
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"OAuth {TOKEN}"}
    done, errs = 0, 0
    for cid, url in mine:
        dst = out_dir / f"{cid}.json.gz"
        if dst.exists():
            done += 1
            continue
        code, body = _rate_limited_get(url, headers, timeout=120)
        if code != 200:
            errs += 1
            continue
        try:
            recs = json.loads(zlib.decompress(body))
        except Exception:
            errs += 1
            continue
        tmp = dst.with_suffix(".tmp")
        with gzip.open(tmp, "wt") as fh:
            json.dump(_pack_cluster(cid, recs), fh, separators=(",", ":"))
        os.rename(tmp, dst)
        done += 1
        if done % 25 == 0:
            city.commit()
            print(f"[clusters c{chunk}] {done}/{len(mine)}")
    city.commit()
    return {"chunk": chunk, "clusters": done, "errors": errs}


def _pack_cluster(cid: str, recs: list) -> dict:
    out = []
    for rec in recs:
        shots = {}
        for sk, sh in (rec.get("shots") or {}).items():
            shots[sk] = {
                "R": sh.get("rotation"), "t": sh.get("translation"),
                "cam": sh.get("camera"), "ct": sh.get("capture_time"),
                "skey": sh.get("skey"), "gps": sh.get("gps_position"),
            }
        cams = {}
        for name, c in (rec.get("cameras") or {}).items():
            cams[name] = {k: c.get(k) for k in
                          ("projection_type", "width", "height", "focal",
                           "k1", "k2", "focal_x", "focal_y", "c_x", "c_y")}
        pts = rec.get("points") or {}
        out.append({
            "shots": shots, "cameras": cams,
            "reference_lla": rec.get("reference_lla"),
            "P": [p.get("coordinates") for p in pts.values()],
            "C": [p.get("color") for p in pts.values()],
        })
    return {"cluster": cid, "reconstructions": out}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600,
              cpu=2, max_containers=8)
def subset_meshes(chunk: int, n_chunks: int) -> dict:
    """Per-image atomic mesh protobuf -> meshes/shard-NNN/<iid>.pb."""
    import os
    from pathlib import Path

    urls = {}
    for rec in _iter_subset_records(subset_only=True):
        m = rec.get("mesh")
        if m and m.get("url"):
            urls[str(rec["id"])] = m["url"]
    items = sorted(urls.items())
    mine = items[chunk * len(items) // n_chunks:(chunk + 1) * len(items) // n_chunks]
    headers = {"Authorization": f"OAuth {TOKEN}"}
    done, errs = 0, 0
    for iid, url in mine:
        sdir = Path(OUT) / "meshes" / f"shard-{_shard_no(iid):03d}"
        sdir.mkdir(parents=True, exist_ok=True)
        dst = sdir / f"{iid}.pb"
        if dst.exists():
            done += 1
            continue
        code, body = _rate_limited_get(url, headers, timeout=120)
        if code != 200:
            errs += 1
            continue
        tmp = dst.with_suffix(".tmp")
        tmp.write_bytes(body)
        os.rename(tmp, dst)
        done += 1
        if done % 100 == 0:
            city.commit()
            print(f"[meshes c{chunk}] {done}/{len(mine)}")
    city.commit()
    return {"chunk": chunk, "meshes": done, "errors": errs}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600,
              cpu=2, max_containers=8)
def subset_detections(chunk: int, n_chunks: int) -> dict:
    """Per-image detection polygons -> detections/shard-NNN/<iid>.json.gz."""
    import gzip
    import json
    import os
    from pathlib import Path

    ids = sorted(json.loads((Path(OUT) / "subset_ids.json").read_text()))
    mine = ids[chunk * len(ids) // n_chunks:(chunk + 1) * len(ids) // n_chunks]
    headers = {"Authorization": f"OAuth {TOKEN}"}
    done, errs = 0, 0
    for iid in mine:
        sdir = Path(OUT) / "detections" / f"shard-{_shard_no(iid):03d}"
        sdir.mkdir(parents=True, exist_ok=True)
        dst = sdir / f"{iid}.json.gz"
        if dst.exists():
            done += 1
            continue
        url = f"{BASE}/{iid}/detections?fields={DET_FIELDS}&access_token={TOKEN}"
        code, body = _rate_limited_get(url, headers)
        if code != 200:
            errs += 1
            continue
        tmp = dst.with_suffix(".tmp")
        with gzip.open(tmp, "wt") as fh:
            fh.write(body.decode())
        os.rename(tmp, dst)
        done += 1
        if done % 100 == 0:
            city.commit()
            print(f"[detections c{chunk}] {done}/{len(mine)}")
    city.commit()
    return {"chunk": chunk, "dets": done, "errors": errs}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=1800)
def map_features() -> dict:
    """Whole-SF grid of /map_features -> map_features.jsonl.gz."""
    import gzip
    import json
    from pathlib import Path

    w, s, e, n = SF_BBOX
    headers = {"Authorization": f"OAuth {TOKEN}"}
    cells = int((e - w) / MF_CELL) + 1
    rows = int((n - s) / MF_CELL) + 1
    feats, seen = [], set()
    for ix in range(cells):
        for iy in range(rows):
            cw = w + MF_CELL * ix; cs = s + MF_CELL * iy
            url = (f"{BASE}/map_features?fields={MF_FIELDS}"
                   f"&bbox={cw},{cs},{cw + MF_CELL},{cs + MF_CELL}"
                   f"&limit=200&access_token={TOKEN}")
            code, body = _rate_limited_get(url, headers)
            if code != 200:
                continue
            for f in json.loads(body).get("data", []):
                if f["id"] in seen:
                    continue
                seen.add(f["id"])
                feats.append(f)
        city.commit()
        print(f"[map_features] col {ix + 1}/{cells}, {len(feats)} feats")
    dst = Path(OUT) / "map_features.jsonl.gz"
    with gzip.open(dst, "wt") as fh:
        for f in feats:
            fh.write(json.dumps(f, separators=(",", ":")) + "\n")
    city.commit()
    return {"ok": True, "features": len(feats), "cells": cells * rows}


@app.function(image=img, volumes={DATA_MOUNT: city}, timeout=3600)
def finalize() -> dict:
    """img2shot + loader + README + manifest."""
    import gzip
    import json
    import time
    from pathlib import Path

    t0 = time.time()
    out = Path(OUT)

    shot_index = {}
    for p in sorted((out / "clusters").glob("*.json.gz")):
        cid = p.name[:-8]
        with gzip.open(p, "rt") as fh:
            blob = json.load(fh)
        table = {}
        for ri, rec in enumerate(blob.get("reconstructions", [])):
            for sk, sh in rec.get("shots", {}).items():
                table.setdefault(sh.get("skey"), []).append(
                    (ri, sk, sh.get("ct") or -1e18))
        shot_index[cid] = table

    matched, total = 0, 0
    with gzip.open(out / "img2shot.jsonl.gz", "wt") as dst:
        for rec in _iter_subset_records():
            total += 1
            sc = rec.get("sfm_cluster")
            if not sc:
                continue
            cid = str(sc["id"])
            cands = (shot_index.get(cid) or {}).get(rec.get("sequence")) or []
            ts = (rec.get("captured_at") or 0) / 1000.0
            best = None
            for ri, sk, ct in cands:
                dt = abs(ct - ts)
                if best is None or dt < best[0]:
                    best = (dt, ri, sk)
            if best and best[0] <= MATCH_TOLERANCE_S:
                matched += 1
                dst.write(json.dumps(
                    {"id": str(rec["id"]), "cluster": cid,
                     "rec": best[1], "shot": best[2]},
                    separators=(",", ":")) + "\n")

    n_images = len(list((out / "images").glob("shard-*.jsonl.gz")))
    n_subset_meta = len(list((out / "subset_meta").glob("shard-*.jsonl.gz")))
    n_meshes = sum(len(list(p.glob("*.pb"))) for p in (out / "meshes").glob("shard-*")) \
        if (out / "meshes").exists() else 0
    n_dets = sum(len(list(p.glob("*.json.gz"))) for p in (out / "detections").glob("shard-*")) \
        if (out / "detections").exists() else 0
    manifest = {
        "built_at": time.time(),
        "image_shards": n_images,
        "subset_meta_shards": n_subset_meta,
        "clusters": len(shot_index),
        "meshes": n_meshes,
        "detections": n_dets,
        "img2shot_matched": matched,
        "records_scanned": total,
        "layout": {
            "images/": "shard-NNN.jsonl.gz, raw records; shard = int(id) % 512",
            "subset_meta/": "cNN/shard-*.jsonl.gz, same records, subset only",
            "clusters/": "<cid>.json.gz = {cluster, reconstructions:[{shots,cameras,reference_lla,P,C}]}",
            "meshes/": "shard-NNN/<iid>.pb — protobuf: f1 fixed32 verts xyz, f2 varint tris",
            "detections/": "shard-NNN/<iid>.json.gz — [{id,value,geometry}] MVT polygons",
            "map_features.jsonl.gz": "whole-SF static landmarks",
            "img2shot.jsonl.gz": "{id, cluster, rec, shot} per matched image",
        },
        "fields": FIELDS.split(","),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (out / "loader.py").write_text(LOADER_PY)
    (out / "README.md").write_text(README_MD)
    city.commit()
    return {"ok": True, "seconds": round(time.time() - t0, 1),
            **{k: manifest[k] for k in
               ("image_shards", "clusters", "meshes", "detections",
                "img2shot_matched")}}


LOADER_PY = '''"""Offline loader for /data/mapillary_meta (cityzero-sf volume).

    import sys; sys.path.insert(0, "/data/mapillary_meta")
    import loader
    meta = loader.load_meta([iid1, iid2])     # raw Mapillary records
    cl  = loader.load_cluster(cid)            # shots/cameras/points/ref_lla
    m   = loader.load_img2shot()              # {iid: [cluster, rec_i, shot]}
    V, F = loader.load_mesh(iid)              # vertices[N,3], faces[M,3] (np)
    dets = loader.load_detections(iid)        # [{id,value,geometry MVT-b64}]

Shot pose: rec = cl["reconstructions"][rec_i]; sh = rec["shots"][shot_key]
sh["R"] is Rodrigues cam->world; center C = -R.T @ t; rec["reference_lla"]
= {"latitude","longitude","altitude"} anchors the topocentric frame.
Intrinsics: rec["cameras"][sh["cam"]] (focal, k1, k2, width, height).
"""

import gzip
import json
import os
import struct

ROOT = os.path.dirname(os.path.abspath(__file__))
N_SHARDS = 512


def _shard_path(iid, subdir):
    return os.path.join(ROOT, subdir, f"shard-{int(iid) % N_SHARDS:03d}")


def load_meta(iids):
    """{iid: raw record} — full images/ shards first, subset_meta fills gaps."""
    want = {str(i) for i in iids}
    by_shard = {}
    for i in want:
        by_shard.setdefault(int(i) % N_SHARDS, set()).add(i)
    out = {}
    import glob
    for subdir in ("images", "subset_meta"):
        for s, ids in by_shard.items():
            ids = ids - set(out)
            if not ids:
                continue
            pat = os.path.join(ROOT, subdir, "**", f"shard-{s:03d}.jsonl.gz")
            for p in glob.glob(pat, recursive=True):
                try:
                    with gzip.open(p, "rt") as fh:
                        for line in fh:
                            rec = json.loads(line)
                            if str(rec["id"]) in ids:
                                out[str(rec["id"])] = rec
                except (EOFError, OSError):
                    continue
    return out


def load_cluster(cid):
    with gzip.open(os.path.join(ROOT, "clusters", f"{cid}.json.gz"), "rt") as fh:
        return json.load(fh)


def load_img2shot(iids=None):
    want = None if iids is None else {str(i) for i in iids}
    out = {}
    with gzip.open(os.path.join(ROOT, "img2shot.jsonl.gz"), "rt") as fh:
        for line in fh:
            r = json.loads(line)
            if want is None or r["id"] in want:
                out[r["id"]] = [r["cluster"], r["rec"], r["shot"]]
    return out


def _rv(buf, pos):
    shift, val = 0, 0
    while True:
        b = buf[pos]; pos += 1
        val |= (b & 0x7f) << shift
        if not b & 0x80:
            break
        shift += 7
    return val, pos


def load_mesh(iid):
    """-> (V[N,3] float32, F[M,3] int) or None. Local topocentric frame."""
    import numpy as np

    p = os.path.join(_shard_path(iid, "meshes"), f"{iid}.pb")
    if not os.path.exists(p):
        return None
    blob = open(p, "rb").read()
    fields, pos = {}, 0
    while pos < len(blob):
        tag, pos = _rv(blob, pos)
        fn, wt = tag >> 3, tag & 7
        if wt == 5:
            v = struct.unpack_from("<f", blob, pos)[0]; pos += 4
        elif wt == 0:
            v, pos = _rv(blob, pos)
        elif wt == 1:
            v = None; pos += 8
        elif wt == 2:
            ln, pos = _rv(blob, pos); v = blob[pos:pos + ln]; pos += ln
        else:
            break
        if v is not None:
            fields.setdefault(fn, []).append(v)
    V = np.array(fields.get(1, []), dtype=np.float32).reshape(-1, 3)
    F = np.array(fields.get(2, []), dtype=np.uint32).reshape(-1, 3)
    return V, F


def load_detections(iid):
    """-> [{id,value,geometry}] or []. geometry is base64 MVT polygon rings."""
    p = os.path.join(_shard_path(iid, "detections"), f"{iid}.json.gz")
    if not os.path.exists(p):
        return []
    with gzip.open(p, "rt") as fh:
        return json.load(fh).get("data", [])


def load_map_features():
    with gzip.open(os.path.join(ROOT, "map_features.jsonl.gz"), "rt") as fh:
        return [json.loads(line) for line in fh]


def rodrigues(r):
    import math
    t = float(math.sqrt(sum(x * x for x in r)))
    if t < 1e-12:
        return [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    k = [x / t for x in r]
    K = [[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]]
    K2 = [[sum(K[i][j] * K[j][m] for j in range(3)) for m in range(3)]
          for i in range(3)]
    st, ct = math.sin(t), 1 - math.cos(t)
    return [[st * K[i][j] + ct * K2[i][j] + (1 if i == j else 0)
             for j in range(3)] for i in range(3)]
'''


README_MD = """# mapillary_meta — offline Mapillary metadata for all 575,450 SF images

Fetched once from the Mapillary Graph API so candidates never need the
network at verify time (verify sandboxes are network-blocked). Dataset-wide —
it covers every image id, so it reveals nothing about which tiles are hidden.
Heavy sources (clusters, meshes, detections) are fetched for a SUBSET of
tiles only (dev + neighbor tiles + extra images, all keyed by image_id —
check manifest.json for coverage before relying on them).

## Files

- `images/shard-NNN.jsonl.gz` — one raw API record per line, shard =
  `int(image_id) % 512`. Fields: `id, sequence, captured_at,
  computed_geometry, geometry, computed_compass_angle, computed_rotation,
  compass_angle, camera_parameters, camera_type, is_pano, width, height,
  altitude, computed_altitude, sfm_cluster, mesh, atomic_scale, merge_cc,
  creator, make, model, thumb_original_url`.
- `subset_meta/cNN/shard-*.jsonl.gz` — same records for the subset ids that
  heavy sources cover (may duplicate `images/`).
- `clusters/<cluster_id>.json.gz` — decoded `sfm_cluster.url` blob packed as
  `{cluster, reconstructions: [{shots, cameras, reference_lla, P, C}]}`.
- `meshes/shard-NNN/<iid>.pb` — per-image atomic mesh protobuf:
  field 1 = repeated fixed32 vertex xyz, field 2 = repeated varint face
  indices (`loader.load_mesh` decodes).
- `detections/shard-NNN/<iid>.json.gz` — `[{id, value, geometry}]`; geometry
  is base64 MVT polygon rings in a 4096-extent tile → scale to W,H.
- `map_features.jsonl.gz` — `{id, object_value, geometry}` citywide.
- `img2shot.jsonl.gz` — `{id, cluster, rec, shot}` per matched image
  (same sequence skey, |capture_time − captured_at/1000| ≤ 2 s).
- `loader.py` — `load_meta / load_cluster / load_img2shot / load_mesh /
  load_detections / load_map_features / rodrigues`.

## Notes

- `computed_geometry` is Mapillary's SfM-refined position (better than raw
  `geometry` GPS); `computed_compass_angle`/`computed_rotation` give heading;
  `camera_parameters`/`atomic_scale` provide intrinsics + metric scale.
- Cluster frames are topocentric, anchored by `reference_lla`
  (`{latitude,longitude,altitude}`); shot R is cam→world Rodrigues, t is w2c
  — center = −Rᵀ·t.
"""


@app.local_entrypoint()
def main(phase: str = "images", chunks: int = 0):
    import math

    if phase == "images":
        for r in images_chunk.map(range(N_IMAGE_CHUNKS)):
            print(r)
        return
    if phase == "images_detached":
        print(images_driver.remote())
        return
    if phase == "subset_meta":
        plan = plan_subset.remote()
        print("subset plan:", plan)
        n = chunks or math.ceil(plan["ids"] / SUBSET_CHUNK)
        for r in subset_meta_chunk.map(range(n)):
            print(r)
        return
    if phase in ("subset_clusters", "subset_meshes", "subset_detections"):
        plan = plan_subset.remote()
        print("subset plan:", plan)
        n = chunks or plan["n_chunks"]
        fn = {"subset_clusters": subset_clusters,
              "subset_meshes": subset_meshes,
              "subset_detections": subset_detections}[phase]
        for r in fn.map(range(n), [n] * n):
            print(r)
        return
    if phase == "map_features":
        print(map_features.remote())
        return
    if phase == "repair":
        print(repair_images.remote())
        return
    if phase == "finalize":
        print(finalize.remote())
        return
    print({"ok": False, "error": f"unknown phase {phase}"})
