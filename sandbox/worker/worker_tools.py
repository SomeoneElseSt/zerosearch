"""Worker helpers preinstalled in the Pi sandbox at /opt/pi/worker/worker_tools.py.

    import sys; sys.path.insert(0, "/opt/pi/worker")
    import worker_tools as wt

Covers the setup every worker used to redo by hand: Mapillary metadata loading,
the topocentric/ENU coordinate convention, shot poses, tile and GPS lookups.
Read-only: nothing here writes to /data.
"""

import json
import math
import os
import sys

DATA_DIR = os.environ.get("ZS_DATA_DIR", "/data")
MAPILLARY_META = os.environ.get("ZS_MAPILLARY_META") or os.path.join(
    DATA_DIR, "mapillary_meta")
RUNS_DIR = os.environ.get("ZS_RUNS_DIR", "/runs")

EARTH_M_PER_DEG = 111320.0  # small-area approximation used across the repo


# ---- Mapillary metadata (thin wrapper over /data/mapillary_meta/loader.py) --

def _loader():
    if MAPILLARY_META not in sys.path:
        sys.path.insert(0, MAPILLARY_META)
    import loader
    return loader


def load_meta(iids) -> dict:
    """{image_id: raw Mapillary record} (images/ shards, subset_meta fills gaps)."""
    return _loader().load_meta(iids)


def load_cluster(cluster_id) -> dict:
    """{cluster, reconstructions: [{shots, cameras, reference_lla, P, C}]}."""
    return _loader().load_cluster(cluster_id)


def load_img2shot(iids=None) -> dict:
    """{image_id: [cluster_id, reconstruction_index, shot_key]} for matched images."""
    return _loader().load_img2shot(iids)


def load_mesh(iid):
    """(V[N,3] float32, F[M,3] uint32) in the cluster's local frame, or None."""
    return _loader().load_mesh(iid)


def load_detections(iid) -> list:
    """[{id, value, geometry}] MVT polygons, or []."""
    return _loader().load_detections(iid)


# ---- tiles / GPS -----------------------------------------------------------

def _read_json(path):
    with open(path) as fh:
        return json.load(fh)


def tiles() -> list:
    """tiles.json entries: [{id, bbox, centroid [lat, lon], count, ...}]."""
    manifest = _read_json(os.path.join(DATA_DIR, "tiles", "tiles.json"))
    return manifest["tiles"] if isinstance(manifest, dict) else manifest


def tile(tile_id) -> dict | None:
    return next((t for t in tiles() if t["id"] == tile_id), None)


def tile_ids() -> list:
    return [t["id"] for t in tiles()]


def tile_index(tile_id) -> list:
    """Image ids in a tile, in tar order (keys of <tile>.index.json sans suffix)."""
    index = _read_json(os.path.join(DATA_DIR, "tiles", f"{tile_id}.index.json"))
    return [os.path.splitext(name)[0] for name in index]


def gps() -> dict:
    """{image_id: (lat, lon)} raw Mapillary GPS from /data/coordinates."""
    meta = _read_json(os.path.join(DATA_DIR, "coordinates", "download_metadata.json"))
    return {iid: (float(c["lat"]), float(c["lon"]))
            for iid, c in meta["downloaded_ids"].items()}


def tile_gps(tile_id) -> dict:
    """{image_id: (lat, lon)} restricted to one tile's images."""
    ids = set(tile_index(tile_id))
    return {iid: ll for iid, ll in gps().items() if iid in ids}


# ---- poses / coordinates ---------------------------------------------------
#
# Convention (validated on a cached cluster against each shot's `gps` field):
# `shot["R"]` is a Rodrigues vector of the WORLD->CAMERA rotation and
# `shot["t"]` is the world->camera translation, i.e. pose = [R | t], the
# OpenSfM convention. The camera center is C = -R^T @ t (median ~6 m from the
# shot GPS, vs ~1.2 km for -R @ t) and the optical axis in world space is the
# third ROW of R (|cos| with the driving direction 0.97, vs 0.03 for the
# column). NOTE: /data/mapillary_meta/loader.py's docstring says "R is
# cam->world" -- that label is wrong, though its C = -R.T @ t formula is right.

def rodrigues(r):
    """Rotation matrix from a Rodrigues vector (3,) -> (3, 3).

    Same math as loader.rodrigues, kept local so first use does not depend on
    the Mapillary loader being importable.
    """
    import numpy as np
    v = np.asarray(r, dtype=float).ravel()
    theta = float(np.linalg.norm(v))
    if theta < 1e-12:
        return np.eye(3)
    k = v / theta
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.sin(theta) * K + (1 - np.cos(theta)) * (K @ K) + np.eye(3)


def shot_R(shot):
    """World->camera rotation (3, 3) from a shot's Rodrigues vector."""
    return rodrigues(shot["R"])


def shot_center(shot):
    """Camera center in the cluster frame: C = -R^T @ t."""
    import numpy as np
    R = shot_R(shot)
    return -R.T @ np.asarray(shot["t"], dtype=float)


def shot_w2c(shot):
    """4x4 world-to-camera matrix: [[R, t], [0, 1]] (its [:3, 3] IS shot['t'])."""
    import numpy as np
    R = shot_R(shot)
    m = np.eye(4)
    m[:3, :3] = R
    m[:3, 3] = np.asarray(shot["t"], dtype=float)
    return m


def shot_c2w(shot):
    """4x4 camera-to-world matrix: [[R^T, C], [0, 1]] with C = -R^T @ t."""
    import numpy as np
    return np.linalg.inv(shot_w2c(shot))


def camera(cam) -> dict:
    """Normalized camera entry: focal/k1/k2/width/height (extra keys kept)."""
    out = dict(cam or {})
    for key in ("focal", "width", "height"):
        if key in out:
            out[key] = float(out[key])
    return out


def lla_to_enu(lat, lon, alt, ref_lla):
    """(east, north, up) metres relative to a reference LLA (topocentric, flat)."""
    dlat = float(lat) - float(ref_lla["latitude"])
    dlon = float(lon) - float(ref_lla["longitude"])
    dalt = float(alt) - float(ref_lla.get("altitude") or 0.0)
    east = dlon * EARTH_M_PER_DEG * math.cos(math.radians(ref_lla["latitude"]))
    north = dlat * EARTH_M_PER_DEG
    return east, north, dalt


def shot_enu(shot, ref_lla):
    """(east, north, up) metres of a shot's camera center relative to reference_lla."""
    C = shot_center(shot)
    return lla_to_enu(ref_lla["latitude"] + C[1] / EARTH_M_PER_DEG,
                      ref_lla["longitude"] + C[0] / (EARTH_M_PER_DEG * math.cos(
                          math.radians(ref_lla["latitude"]))),
                      (ref_lla.get("altitude") or 0.0) + C[2], ref_lla)


def cluster_shots(cluster) -> list:
    """Flatten a cluster into [{cluster, rec, key, shot, ref_lla, camera}]."""
    rows = []
    for rec_i, rec in enumerate(cluster.get("reconstructions") or []):
        ref_lla = rec.get("reference_lla") or {}
        cameras = rec.get("cameras") or {}
        for key, shot in (rec.get("shots") or {}).items():
            rows.append({"cluster": cluster.get("cluster"), "rec": rec_i,
                         "key": key, "shot": shot, "ref_lla": ref_lla,
                         "camera": cameras.get(shot.get("cam"))})
    return rows
