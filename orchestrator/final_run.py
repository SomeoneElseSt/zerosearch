"""Neighbourhood-scale final run (OVERNIGHT.md 10:00 step).

Takes the champion method's frozen run.py (default: current champion from the
hub leaderboard) and runs it ONCE through the gateway over a whole
neighbourhood — `--tiles <all tiles>` (a tiles.json tree node, or N
centroid-adjacent dev tiles) — then renders a flythrough for the demo.
This tests whether the METHOD scales; our own merging is not the product.

  uv run --with modal final_run.py [--method agent/exp] [--node node-XXXX | --n-tiles 4]
                                   [--gpu A100-80GB] [--budget 40]
  uv run --with modal final_run.py --dev-test      # baseline on 3 adjacent dev tiles, 1 L4
  uv run --with modal final_run.py --merge-fallback  # per-tile runs + our merge, if
                                                    # the champion can't handle >1 tile

Everything goes through the gateway — no direct GPU use.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HUB_URL = os.environ.get("ZS_HUB_URL", "https://stiven-martinez--zerosearch-hub-api.us-east.modal.run")
GATEWAY_URL = os.environ.get("ZS_GATEWAY_URL", "https://stiven-martinez--zerosearch-gateway-api.us-east.modal.run")
DATA_VOLUME = "cityzero-sf"
PRIVATE_VOLUME = "zerosearch-private"
RUNS_VOLUME = "zerosearch-runs"
BASELINE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "verifier", "baseline")
POLL_SECONDS = 15
MAX_PARALLEL = 4


def token() -> str:
    tok = os.environ.get("ZEROSEARCH_TOKEN", "")
    if tok:
        return tok
    path = os.path.expanduser("~/.config/zerosearch/hub_token")
    return open(path).read().strip() if os.path.exists(path) else ""


def http(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "X-Zerosearch-Token": token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = resp.read()
            return resp.status, json.loads(payload) if payload else {}
    except urllib.error.HTTPError as error:
        return error.code, {"error": error.read().decode()[:400]}
    except Exception as error:
        return 0, {"error": f"{type(error).__name__}: {error}"}


def vol_get(volume: str, remote: str, local_dir: str) -> str:
    code = subprocess.run(["modal", "volume", "get", volume, remote, local_dir],
                          capture_output=True, text=True).returncode
    if code != 0:
        raise RuntimeError(f"volume get {volume}:{remote} failed")
    return os.path.join(local_dir, os.path.basename(remote.rstrip("/")))


def vol_put(volume: str, local: str, remote_dir: str) -> None:
    code = subprocess.run(["modal", "volume", "put", volume, local, remote_dir,
                           "--force"], capture_output=True, text=True).returncode
    if code != 0:
        raise RuntimeError(f"volume put {local} -> {volume}:{remote_dir} failed")


def write_summary(final_id: str, summary: dict, work: str) -> None:
    """Persist the driver's decisions + outcomes to the runs volume."""
    path = os.path.join(work, "final_run_summary.json")
    with open(path, "w") as fh:
        json.dump(summary, fh, indent=2)
    try:
        vol_put(RUNS_VOLUME, path, f"{final_id}/")
    except Exception as error:
        print(f"summary upload failed: {error}")


def hidden_tiles(work: str) -> set[str]:
    try:
        path = vol_get(PRIVATE_VOLUME, "hidden_tiles.json", work)
        data = json.load(open(path))
        for key in ("hidden", "hidden_tiles", "tiles"):
            val = data.get(key)
            if isinstance(val, list):
                return {v if isinstance(v, str) else v.get("id") for v in val}
    except Exception:
        pass
    return set()


def descendants(tiles_json: dict, node: str) -> list[str]:
    tiles = {t["id"] for t in tiles_json["tiles"]}
    nodes = {nd["id"]: nd for nd in tiles_json["tree"]}
    if node in tiles:
        return [node]
    if node not in nodes:
        raise SystemExit(f"unknown node {node}")
    out, frontier = [], list(nodes[node].get("children") or [])
    while frontier:
        cur = frontier.pop()
        if cur in tiles:
            out.append(cur)
        elif cur in nodes:
            frontier.extend(nodes[cur].get("children") or [])
    if not out:
        raise SystemExit(f"node {node} has no descendant tiles")
    return sorted(out)


def pick_tiles(tiles_json: dict, node: str, explicit: list[str], n_tiles: int,
               seed_tile: str, dev_only: set[str]) -> list[str]:
    tile_ids = {t["id"] for t in tiles_json["tiles"]}
    if explicit:
        missing = [t for t in explicit if t not in tile_ids]
        if missing:
            raise SystemExit(f"unknown tiles: {missing}")
        return explicit
    if node:
        picked = descendants(tiles_json, node)
        skipped = [t for t in picked if t in dev_only]
        if skipped:
            print(f"node {node}: skipping hidden tiles {skipped}")
        return [t for t in picked if t not in dev_only]
    dev = [t for t in tiles_json["tiles"] if t["id"] not in dev_only]
    if seed_tile and seed_tile in tile_ids:
        centroid = next(t["centroid"] for t in tiles_json["tiles"]
                        if t["id"] == seed_tile)
    else:
        centroid = dev[0]["centroid"]
    ordered = sorted(dev, key=lambda t: (
        (t["centroid"][0] - centroid[0]) ** 2 +
        (t["centroid"][1] - centroid[1]) ** 2))
    return [t["id"] for t in ordered[:n_tiles]]


def fetch_method(agent_id: str | None, exp_id: str | None, work: str) -> str:
    dest = os.path.join(work, "method")
    os.makedirs(dest, exist_ok=True)
    if not agent_id or not exp_id:
        _, body = http(f"{HUB_URL}/leaderboard")
        cands = body.get("candidates", [])
        champ = body.get("champion")
        pick = next((c for c in cands if (c.get("exp_id") or c.get("id")) == champ),
                    cands[0] if cands else None)
        if not pick:
            raise SystemExit("no leaderboard candidates; pass --method agent/exp")
        agent_id = pick.get("agent_id")
        exp_id = pick.get("exp_id") or pick.get("id")
        print(f"champion method: {agent_id}/{exp_id}")
    remote_dir = f"{agent_id}/{exp_id}"
    vol_get(RUNS_VOLUME, f"{remote_dir}/run.py", dest)
    listing = subprocess.run(["modal", "volume", "ls", "--json", RUNS_VOLUME, remote_dir],
                             capture_output=True, text=True)
    try:
        names = [str(e.get("Filename", e) if isinstance(e, dict) else e)
                 for e in json.loads(listing.stdout)]
    except Exception:
        names = []
    for name in names:
        if name.endswith(".py") and name != "run.py":
            vol_get(RUNS_VOLUME, f"{remote_dir}/{name}", dest)
    if not os.path.exists(os.path.join(dest, "run.py")):
        raise SystemExit(f"run.py not found at {RUNS_VOLUME}:{remote_dir}")
    return dest


# ------------------------------------------------------------- merge worker
# Runs inside the research image via the gateway as <final>-merge/run.py.
# argv contract (fixed by the gateway): --tiles <csv> --work-dir <dir>.
MERGE_RUN_PY = '''"""Neighbourhood merge: GPS-anchor + shared-image Sim(3) + splat dedup."""
import argparse
import json
import math
import os
from collections import deque
from pathlib import Path

import numpy as np

EXP_DIRS = "@@EXP_DIRS@@".split(",")
DEDUP_VOXEL = float("@@DEDUP_VOXEL@@")
PLY_DTYPES = {"float": "<f4", "float32": "<f4", "double": "<f8",
              "uchar": "<u1", "uint8": "<u1", "char": "<i1", "int": "<i4",
              "uint": "<u4", "short": "<i2", "ushort": "<u2"}
RENDER_W = 960


def read_ply(path):
    buf = open(path, "rb").read()
    end = buf.index(b"end_header\\n") + len(b"end_header\\n")
    props, n = [], 0
    for line in buf[:end].decode("ascii", "replace").splitlines():
        p = line.split()
        if p[:2] == ["element", "vertex"]:
            n = int(p[2])
        elif p[0] == "property" and p[1] != "list":
            props.append((p[2], PLY_DTYPES[p[1]]))
    dt = np.dtype([(name, t) for name, t in props])
    arr = np.frombuffer(buf, dtype=dt, count=n, offset=end)
    return {name: np.asarray(arr[name]) for name in arr.dtype.names}, [p for p, _ in props]


def write_ply(path, fields, order):
    n = len(next(iter(fields.values())))
    header = ("ply\\nformat binary_little_endian 1.0\\n"
              f"element vertex {n}\\n" +
              "".join(f"property float {p}\\n" for p in order) + "end_header\\n")
    dt = np.dtype([(p, "<f4") for p in order])
    out = np.zeros(n, dtype=dt)
    for p in order:
        out[p] = np.asarray(fields[p], dtype="<f4")
    open(path, "wb").write(header.encode() + out.tobytes())


def qvec_tvec_to_c2w(qvec, tvec):
    w, x, y, z = qvec
    R = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])
    c2w = np.eye(4)
    c2w[:3, :3] = R.T
    c2w[:3, 3] = -R.T @ np.asarray(tvec, dtype=np.float64)
    return c2w


def R_to_quat_wxyz(R):
    m = R
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        q = [0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s,
             (m[1, 0] - m[0, 1]) / s]
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(max(1e-12, 1.0 + m[0, 0] - m[1, 1] - m[2, 2])) * 2
        q = [(m[2, 1] - m[1, 2]) / s, 0.25 * s, (m[0, 1] + m[1, 0]) / s,
             (m[0, 2] + m[2, 0]) / s]
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(max(1e-12, 1.0 + m[1, 1] - m[0, 0] - m[2, 2])) * 2
        q = [(m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s, 0.25 * s,
             (m[1, 2] + m[2, 1]) / s]
    else:
        s = math.sqrt(max(1e-12, 1.0 + m[2, 2] - m[0, 0] - m[1, 1])) * 2
        q = [(m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s,
             (m[1, 2] + m[2, 1]) / s, 0.25 * s]
    n = math.sqrt(sum(v * v for v in q))
    return [v / n for v in q]


def c2w_to_qvec_tvec(c2w):
    w2c = np.linalg.inv(c2w)
    return R_to_quat_wxyz(w2c[:3, :3]), w2c[:3, 3].tolist()


def sim3(src, dst):
    """Umeyama Sim(3): dst ~= s*R@src + t -> (s, R, t) or None."""
    if len(src) < 3:
        return None
    xm, ym = src.mean(0), dst.mean(0)
    xc, yc = src - xm, dst - ym
    var = float((xc ** 2).sum())
    if var < 1e-9:
        return None
    u, d, vt = np.linalg.svd(yc.T @ xc / len(src))
    S = np.eye(3)
    if np.linalg.det(u @ vt) < 0:
        S[2, 2] = -1
    R = u @ S @ vt
    s = float(np.trace(np.diag(d) @ S) / (var / len(src)))
    return s, R, ym - s * R @ xm


def apply_T(points, T):
    return (T[:3, :3] @ points.T).T + T[:3, 3]


def quat_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return [aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw]


def load_gps(data_dir):
    path = Path(data_dir) / "coordinates" / "download_metadata.json"
    raw = json.loads(path.read_text())["downloaded_ids"]
    out = {}
    for k, v in raw.items():
        name = k if k.endswith(".jpg") else f"{k}.jpg"
        out[name] = (float(v["lat"]), float(v["lon"]))
    return out


def anchor_tile(tile, gm):
    """GPS similarity anchor: recon frame -> meters. Returns 4x4 T + stats."""
    names = [n for n in tile["cams"] if Path(n).name in gm]
    if len(names) < 3:
        return None, names
    centers = np.stack([qvec_tvec_to_c2w(tile["cams"][n]["qvec"],
                                         tile["cams"][n]["tvec"])[:3, 3]
                        for n in names])
    gpts = np.stack([gm[Path(n).name] for n in names])
    c_mean, g_mean = centers.mean(0), gpts.mean(0)
    _, _, vt = np.linalg.svd(centers - c_mean, full_matrices=False)
    if np.linalg.det(vt) < 0:
        vt[-1] *= -1  # keep the basis right-handed so the anchor stays a rotation
    p2 = (centers - c_mean) @ vt[:2].T
    u = p2[:, 0] + 1j * p2[:, 1]
    g = gpts - g_mean
    v = g[:, 0] + 1j * g[:, 1]
    denom = (u @ np.conj(u)).real
    if abs(denom) < 1e-9:
        return None, names
    z = (v @ np.conj(u)) / denom
    s, ang = abs(z), float(np.angle(z))
    P = np.eye(3)
    P[:2, :2] = np.array([[math.cos(ang), -math.sin(ang)],
                          [math.sin(ang), math.cos(ang)]])
    T = np.eye(4)
    A = s * P @ vt
    T[:3, :3] = A
    T[:3, 3] = np.array([g_mean[0], g_mean[1], 0.0]) - A @ c_mean
    return T, names


def refine_shared(tiles, report):
    """BFS from the largest tile: pull neighbours onto it via shared images."""
    order = sorted(range(len(tiles)), key=lambda i: -len(tiles[i]["names"]))
    bnames = [{Path(n).name for n in t["names"]} for t in tiles]
    fixed, queue = {order[0]}, deque([order[0]])
    while queue:
        i = queue.popleft()
        centres_i = {Path(n).name: apply_T(
            qvec_tvec_to_c2w(c["qvec"], c["tvec"])[:3, 3][None], tiles[i]["T"])[0]
            for n, c in tiles[i]["cams"].items()}
        for j in (j for j in order if j not in fixed):
            shared = sorted(set(centres_i) & bnames[j])
            if len(shared) < 3:
                continue
            xa = np.stack([centres_i[n] for n in shared])
            xb = np.stack([apply_T(qvec_tvec_to_c2w(
                tiles[j]["cams"][n]["qvec"], tiles[j]["cams"][n]["tvec"]
            )[:3, 3][None], tiles[j]["T"])[0] for n in shared])
            before = float(np.linalg.norm(xb - xa, axis=1).mean())
            fit = sim3(xb, xa)
            if fit is None:
                continue
            s2, R2, t2 = fit
            T2 = np.eye(4)
            T2[:3, :3] = s2 * R2
            T2[:3, 3] = t2
            after = float(np.linalg.norm(apply_T(xb, T2) - xa, axis=1).mean())
            if after > before * 0.9:
                continue
            tiles[j]["T"] = T2 @ tiles[j]["T"]
            fixed.add(j)
            queue.append(j)
            report["shared_refines"].append(
                {"onto": tiles[i]["dir"], "tile": tiles[j]["dir"],
                 "shared": len(shared), "scale": s2,
                 "mean_err_m": [before, after]})


def merge_tile(tile, merged_cams, merged_fields, prop_order, occupied, report):
    T = tile["T"]
    s = float(np.linalg.norm(T[:3, :3], axis=0).mean())
    Rw = T[:3, :3] / s  # rotation part only; camera extrinsics stay rigid
    for name, cam in tile["cams"].items():
        key = Path(name).name
        if key in merged_cams:
            continue
        c2w = qvec_tvec_to_c2w(cam["qvec"], cam["tvec"])
        c_new = apply_T(c2w[:3, 3][None], T)[0]
        w2c_R = (Rw @ c2w[:3, :3]).T
        merged_cams[key] = {**cam, "qvec": R_to_quat_wxyz(w2c_R),
                            "tvec": (-w2c_R @ c_new).tolist()}
    fields, names = read_ply(tile["ply"])
    means_w = apply_T(np.stack([fields["x"], fields["y"], fields["z"]], 1), T)
    vox = [tuple(v) for v in np.floor(means_w / DEDUP_VOXEL).astype(np.int64)]
    keep = np.array([v not in occupied for v in vox])
    occupied.update(v for v, k in zip(vox, keep) if k)
    report["dropped_gaussians"] += int((~keep).sum())
    fields["x"], fields["y"], fields["z"] = means_w[keep].T
    Rq = R_to_quat_wxyz(T[:3, :3] / s)
    if all(f"rot_{i}" in fields for i in range(4)):
        rots = np.array([quat_mul(Rq, r) for r in np.stack(
            [fields[f"rot_{i}"] for i in range(4)], 1)[keep]])
        for i in range(4):
            fields[f"rot_{i}"] = rots[:, i]
    for i in range(3):
        key = f"scale_{i}"
        if key in fields:
            fields[key] = fields[key][keep] + math.log(max(s, 1e-9))
    for p in names:
        if p not in ("x", "y", "z") and not p.startswith(("rot_", "scale_")):
            fields[p] = fields[p][keep]
    order = names if prop_order is None else prop_order
    for p in names:
        merged_fields.setdefault(p, []).append(np.asarray(fields[p]))
    return order


def flythrough(merged_cams, fields, order, out_dir, frames=48):
    import torch
    from gsplat import rasterization
    from PIL import Image

    n = len(fields["x"])
    means = torch.from_numpy(np.stack(
        [fields["x"], fields["y"], fields["z"]], 1).astype(np.float32)).cuda()
    scales = torch.from_numpy(np.exp(np.stack(
        [fields.get(f"scale_{i}", np.full(n, -6.0)) for i in range(3)],
        1)).astype(np.float32)).cuda()
    quats = torch.from_numpy(np.stack(
        [fields.get(f"rot_{i}", np.zeros(n)) for i in range(4)],
        1).astype(np.float32)).cuda()
    quats = quats / quats.norm(dim=-1, keepdim=True).clamp(min=1e-9)
    opac = torch.from_numpy(np.asarray(
        fields.get("opacity", np.zeros(n))).astype(np.float32)).cuda()
    if "f_dc_0" in fields:
        dc = np.stack([fields[f"f_dc_{i}"] for i in range(3)], 1)
        cols = np.clip(0.5 + 0.28209479177387814 * dc, 0, 1)
    else:
        cols = np.stack([fields.get(c, np.zeros(n)) / 255.0
                         for c in ("red", "green", "blue")], 1)
    colors = torch.from_numpy(cols.astype(np.float32)).cuda()

    centers = np.stack([qvec_tvec_to_c2w(c["qvec"], c["tvec"])[:3, 3]
                        for c in merged_cams.values()])
    centered = centers - centers.mean(0)
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    axis, up = vt[0], (vt[1] if vt.shape[0] > 1 else np.array([0, 0, 1.0]))
    if abs(axis[2]) > 0.9:
        axis = up
    orderc = np.argsort(centered @ axis)
    idx = np.linspace(0, len(orderc) - 1, min(frames, len(orderc))).astype(int)
    cs = centers[orderc][idx]
    off = float(np.ptp(cs @ axis)) * 0.03
    lat = np.cross(up, axis)
    lat /= np.linalg.norm(lat) + 1e-9
    poses = []
    for i, c in enumerate(cs):
        i0, i1 = max(i - 2, 0), min(i + 3, len(cs))
        fwd = cs[i1 - 1] - cs[i0]
        fwd = fwd - up * np.dot(fwd, up)
        fwd = axis if np.linalg.norm(fwd) < 1e-6 else fwd / np.linalg.norm(fwd)
        right = np.cross(fwd, up)
        right /= np.linalg.norm(right) + 1e-9
        true_up = np.cross(right, fwd)
        p = np.eye(4)
        p[:3, :3] = np.stack([right, -true_up, fwd], axis=1)
        p[:3, 3] = c + lat * off + up * (off * 0.3)
        poses.append(p)
    poses = np.stack(poses)

    cams = list(merged_cams.values())
    med_w, med_h = np.median([c["w"] for c in cams]), np.median([c["h"] for c in cams])
    fx = np.median([c["fx"] for c in cams]) * RENDER_W / med_w
    fy = np.median([c["fy"] for c in cams]) * RENDER_W / med_w
    h = int(round(RENDER_W * med_h / med_w / 8) * 8)
    K = np.array([[fx, 0, RENDER_W / 2], [0, fy, h / 2], [0, 0, 1]], np.float32)
    viewmats = torch.from_numpy(np.linalg.inv(poses).astype(np.float32)).cuda()
    Ks = torch.from_numpy(K[None]).repeat(len(poses), 1, 1).cuda()
    blank = 0
    for i in range(len(viewmats)):
        render, _, _ = rasterization(
            means=means, quats=quats, scales=scales,
            opacities=torch.sigmoid(opac), colors=colors,
            viewmats=viewmats[i:i + 1], Ks=Ks[i:i + 1],
            width=RENDER_W, height=h, sh_degree=None, packed=True)
        frame = (render.clamp(0, 1).cpu().numpy()[0] * 255).astype(np.uint8)
        blank += int(frame.std() < 5)
        Image.fromarray(frame).save(out_dir / f"frame_{i:04d}.png")
    return {"frames": len(viewmats), "blank_frames": blank}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiles", default="")
    ap.add_argument("--work-dir", required=True)
    args = ap.parse_args()
    out = Path(args.work_dir) / "out"
    fly_dir = out / "flythrough"
    fly_dir.mkdir(parents=True, exist_ok=True)

    gm_raw = load_gps(os.environ.get("DATA_DIR", "/data"))
    lats = [v[0] for v in gm_raw.values()] or [37.75]
    lons = [v[1] for v in gm_raw.values()] or [-122.45]
    lat0, lon0 = sum(lats) / len(lats), sum(lons) / len(lons)
    gm = {k: np.array([(v[1] - lon0) * 111320.0 * math.cos(math.radians(lat0)),
                       (v[0] - lat0) * 110540.0]) for k, v in gm_raw.items()}

    tiles = []
    for d in EXP_DIRS:
        d = d.strip()
        cams_p, ply_p = Path(d) / "out" / "cameras.json", Path(d) / "out" / "splat.ply"
        if not cams_p.exists() or not ply_p.exists():
            print(f"[merge] skip {d}: missing outputs", flush=True)
            continue
        tiles.append({"dir": d, "cams": json.loads(cams_p.read_text()), "ply": ply_p})
    if not tiles:
        raise SystemExit("no tile outputs to merge")

    report = {"tiles": [], "shared_refines": [], "dropped_gaussians": 0}
    for tile in tiles:
        T, names = anchor_tile(tile, gm)
        tile["T"] = T if T is not None else np.eye(4)
        tile["names"] = names
        report["tiles"].append({"dir": tile["dir"], "registered": len(tile["cams"]),
                                "gps_anchored": T is not None,
                                "n_anchor_cams": len(names)})
        if T is None:
            print(f"[merge] {tile['dir']}: no GPS anchor; left unaligned", flush=True)
    refine_shared(tiles, report)

    merged_cams, merged_fields, prop_order, occupied = {}, {}, None, set()
    for idx in sorted(range(len(tiles)), key=lambda i: -len(tiles[i]["names"])):
        prop_order = merge_tile(tiles[idx], merged_cams, merged_fields,
                                prop_order, occupied, report)
    fields = {p: np.concatenate(v) for p, v in merged_fields.items()}
    write_ply(out / "splat.ply", fields, prop_order)
    (out / "cameras.json").write_text(json.dumps(merged_cams))
    report["merged_cameras"] = len(merged_cams)
    report["merged_gaussians"] = int(len(fields[prop_order[0]])) if prop_order else 0
    print(f"[merge] cameras={report['merged_cameras']} "
          f"gaussians={report['merged_gaussians']} "
          f"dropped={report['dropped_gaussians']}", flush=True)

    try:
        report["render"] = flythrough(merged_cams, fields, prop_order, fly_dir)
        print(f"[render] {report['render']}", flush=True)
    except Exception as error:
        print(f"[render] skipped: {type(error).__name__}: {error}", flush=True)
    (out / "merge_report.json").write_text(json.dumps(report, indent=2))
    (out / "method.md").write_text(
        "# Neighbourhood merge\\n\\nPer-tile runs merged via GPS similarity "
        "anchor + shared-image Sim(3) refinement; border-gaussian dedup in "
        f"{DEDUP_VOXEL}m voxels.\\n\\nTiles merged: {len(tiles)}\\n" +
        "\\n".join(f"- {t['dir']} ({len(t['names'])} cams)" for t in tiles) + "\\n")
    (out / "summary.md").write_text(
        f"Merged {len(tiles)} tile reconstructions: {report['merged_cameras']} "
        f"cameras, {report['merged_gaussians']} gaussians "
        f"({report['dropped_gaussians']} dropped at borders).\\n")


if __name__ == "__main__":
    main()
'''


# Render-only worker: flythrough frames on an existing exp's out/. Same gateway
# argv contract; EXP_DIR is baked in by final_run.py.
RENDER_RUN_PY = '''"""Flythrough render for a finished exp dir."""
import argparse
import json
from pathlib import Path

import numpy as np

EXP_DIR = "@@EXP_DIR@@"
PLY_DTYPES = {"float": "<f4", "float32": "<f4", "double": "<f8",
              "uchar": "<u1", "uint8": "<u1", "char": "<i1", "int": "<i4",
              "uint": "<u4", "short": "<i2", "ushort": "<u2"}
RENDER_W = 960


def qvec_tvec_to_c2w(qvec, tvec):
    w, x, y, z = qvec
    R = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])
    c2w = np.eye(4)
    c2w[:3, :3] = R.T
    c2w[:3, 3] = -R.T @ np.asarray(tvec, dtype=np.float64)
    return c2w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiles", default="")
    ap.add_argument("--work-dir", required=True)
    args = ap.parse_args()
    src = Path(EXP_DIR) / "out"
    out = Path(args.work_dir) / "out"
    fly_dir = out / "flythrough"
    fly_dir.mkdir(parents=True, exist_ok=True)

    buf = open(src / "splat.ply", "rb").read()
    end = buf.index(b"end_header\\n") + len(b"end_header\\n")
    props, n = [], 0
    for line in buf[:end].decode("ascii", "replace").splitlines():
        p = line.split()
        if p[:2] == ["element", "vertex"]:
            n = int(p[2])
        elif p[0] == "property" and p[1] != "list":
            props.append((p[2], PLY_DTYPES[p[1]]))
    dt = np.dtype([(name, t) for name, t in props])
    arr = np.frombuffer(buf, dtype=dt, count=n, offset=end)
    fields = {name: np.asarray(arr[name]) for name in arr.dtype.names}
    cams = json.loads((src / "cameras.json").read_text())

    import torch
    from gsplat import rasterization
    from PIL import Image

    means = torch.from_numpy(np.stack(
        [fields["x"], fields["y"], fields["z"]], 1).astype(np.float32)).cuda()
    scales = torch.from_numpy(np.exp(np.stack(
        [fields.get(f"scale_{i}", np.full(n, -6.0)) for i in range(3)],
        1)).astype(np.float32)).cuda()
    quats = torch.from_numpy(np.stack(
        [fields.get(f"rot_{i}", np.zeros(n)) for i in range(4)],
        1).astype(np.float32)).cuda()
    quats = quats / quats.norm(dim=-1, keepdim=True).clamp(min=1e-9)
    opac = torch.from_numpy(np.asarray(
        fields.get("opacity", np.zeros(n))).astype(np.float32)).cuda()
    if "f_dc_0" in fields:
        dc = np.stack([fields[f"f_dc_{i}"] for i in range(3)], 1)
        cols = np.clip(0.5 + 0.28209479177387814 * dc, 0, 1)
    else:
        cols = np.stack([fields.get(c, np.zeros(n)) / 255.0
                         for c in ("red", "green", "blue")], 1)
    colors = torch.from_numpy(cols.astype(np.float32)).cuda()

    centers = np.stack([qvec_tvec_to_c2w(c["qvec"], c["tvec"])[:3, 3]
                        for c in cams.values()])
    centered = centers - centers.mean(0)
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    axis, up = vt[0], (vt[1] if vt.shape[0] > 1 else np.array([0, 0, 1.0]))
    if abs(axis[2]) > 0.9:
        axis = up
    order = np.argsort(centered @ axis)
    idx = np.linspace(0, len(order) - 1, min(48, len(order))).astype(int)
    cs = centers[order][idx]
    off = float(np.ptp(cs @ axis)) * 0.03
    lat = np.cross(up, axis)
    lat /= np.linalg.norm(lat) + 1e-9
    poses = []
    for i, c in enumerate(cs):
        i0, i1 = max(i - 2, 0), min(i + 3, len(cs))
        fwd = cs[i1 - 1] - cs[i0]
        fwd = fwd - up * np.dot(fwd, up)
        fwd = axis if np.linalg.norm(fwd) < 1e-6 else fwd / np.linalg.norm(fwd)
        right = np.cross(fwd, up)
        right /= np.linalg.norm(right) + 1e-9
        true_up = np.cross(right, fwd)
        p = np.eye(4)
        p[:3, :3] = np.stack([right, -true_up, fwd], axis=1)
        p[:3, 3] = c + lat * off + up * (off * 0.3)
        poses.append(p)
    poses = np.stack(poses)
    cam_list = list(cams.values())
    med_w = np.median([c["w"] for c in cam_list])
    med_h = np.median([c["h"] for c in cam_list])
    fx = np.median([c["fx"] for c in cam_list]) * RENDER_W / med_w
    fy = np.median([c["fy"] for c in cam_list]) * RENDER_W / med_w
    h = int(round(RENDER_W * med_h / med_w / 8) * 8)
    K = np.array([[fx, 0, RENDER_W / 2], [0, fy, h / 2], [0, 0, 1]], np.float32)
    viewmats = torch.from_numpy(np.linalg.inv(poses).astype(np.float32)).cuda()
    Ks = torch.from_numpy(K[None]).repeat(len(poses), 1, 1).cuda()
    blank = 0
    for i in range(len(viewmats)):
        render, _, _ = rasterization(
            means=means, quats=quats, scales=scales,
            opacities=torch.sigmoid(opac), colors=colors,
            viewmats=viewmats[i:i + 1], Ks=Ks[i:i + 1],
            width=RENDER_W, height=h, sh_degree=None, packed=True)
        frame = (render.clamp(0, 1).cpu().numpy()[0] * 255).astype(np.uint8)
        blank += int(frame.std() < 5)
        Image.fromarray(frame).save(fly_dir / f"frame_{i:04d}.png")
    stats = {"frames": len(viewmats), "blank_frames": blank,
             "gaussians": int(n), "cameras": len(cams), "source": EXP_DIR}
    (out / "render_stats.json").write_text(json.dumps(stats))
    print(f"[render] {stats}", flush=True)


if __name__ == "__main__":
    main()
'''


# ------------------------------------------------------------- driver

def submit(agent: str, exp: str, gpu: str, tiles: list[str],
           timeout: int) -> tuple[int, dict]:
    return http(f"{GATEWAY_URL}/run", "POST", {
        "agent_id": agent, "exp_id": exp, "gpu": gpu,
        "timeout_s": timeout, "tiles": tiles, "queue_wait_s": 180,
        "justification": "final neighbourhood run for the 10:00 demo"})


def poll(call_id: str, timeout_s: int) -> dict:
    deadline = time.time() + timeout_s + 600
    while time.time() < deadline:
        status, body = http(f"{GATEWAY_URL}/run/{call_id}")
        if status == 200:
            return body
        time.sleep(POLL_SECONDS)
    return {"status": "poll_timeout", "call_id": call_id}


def stage_exp(final_id: str, exp_id: str, src_dir: str, work: str) -> None:
    stage = os.path.join(work, "stage", exp_id)
    os.makedirs(stage, exist_ok=True)
    for name in os.listdir(src_dir):
        if name.endswith(".py"):
            shutil.copy(os.path.join(src_dir, name), stage)
    vol_put(RUNS_VOLUME, stage, f"{final_id}/{exp_id}/")


def stage_script(final_id: str, exp_id: str, code: str, work: str) -> None:
    stage = os.path.join(work, "stage", exp_id)
    os.makedirs(stage, exist_ok=True)
    open(os.path.join(stage, "run.py"), "w").write(code)
    vol_put(RUNS_VOLUME, stage, f"{final_id}/{exp_id}/")


def render_flythrough(final_id: str, exp_dir: str, anchor_tile: str,
                      gpu: str, timeout: int) -> tuple[dict, float]:
    exp_id = f"{final_id}-render"
    stage_script(final_id, exp_id,
                 RENDER_RUN_PY.replace("@@EXP_DIR@@", exp_dir), work)
    status, body = submit(final_id, exp_id, gpu, [anchor_tile], timeout)
    if status != 200 or "call_id" not in body:
        print(f"render submit failed: {body}")
        return {}, 0.0
    print(f"render submitted {body['call_id']}")
    result = poll(body["call_id"], timeout)
    print(f"render: {result.get('status')} "
          f"{result.get('seconds', 0):.0f}s ${result.get('cost_usd', 0):.3f}")
    print((result.get("stdout_tail") or "")[-800:])
    return result, float(result.get("cost_usd") or 0)


def run_full(final_id: str, method_dir: str, tiles: list[str], args,
             work: str) -> int:
    """Default path: ONE gateway run of the champion run.py over all tiles."""
    exp_id = f"{final_id}-full"
    stage_exp(final_id, exp_id, method_dir, work)
    status, body = submit(final_id, exp_id, args.gpu, tiles, args.timeout)
    if status != 200 or "call_id" not in body:
        print(f"submit failed: {body}")
        return 1
    print(f"full run submitted {body['call_id']} on {len(tiles)} tiles")
    result = poll(body["call_id"], args.timeout)
    spent = float(result.get("cost_usd") or 0)
    print(f"full run: {result.get('status')} {result.get('seconds', 0):.0f}s "
          f"${spent:.2f}")
    print((result.get("stdout_tail") or "")[-2000:])
    summary = {"mode": "full", "tiles": tiles, "exp_id": exp_id,
               "call_id": body["call_id"], "run": result}
    if result.get("status") != "ok":
        print("champion could not handle the neighbourhood — "
              "retry with --merge-fallback (per-tile runs + our merge)")
        write_summary(final_id, {**summary, "ok": False, "cost_usd": spent}, work)
        return 1
    render_status, rcost = render_flythrough(final_id, f"/runs/{final_id}/{exp_id}",
                                             tiles[0], args.render_gpu, args.timeout)
    spent += rcost
    print(f"total spend ${spent:.2f} (budget ${args.budget:.2f})")
    print(f"outputs at {RUNS_VOLUME}:{final_id}/{exp_id}/out/ + "
          f"{final_id}/{final_id}-render/out/flythrough/")
    write_summary(final_id, {**summary, "ok": True, "cost_usd": spent,
                             "render": render_status}, work)
    return 0


def run_merge_fallback(final_id: str, method_dir: str, tiles: list[str],
                       args, work: str) -> int:
    """Fallback: per-tile runs then our GPS/Sim(3) merge — only when the
    champion's run.py can't handle multiple tiles itself."""
    spent, results, running = 0.0, {}, {}
    pending = list(tiles)
    while pending or running:
        while pending and len(running) < args.parallel and spent < args.budget:
            tile = pending.pop(0)
            exp_id = f"{final_id}-nb-{tile}"
            stage_exp(final_id, exp_id, method_dir, work)
            status, body = submit(final_id, exp_id, args.gpu, [tile], args.timeout)
            if status != 200 or "call_id" not in body:
                results[tile] = {"status": "submit_failed", "detail": body}
                print(f"[{tile}] submit failed: {body}")
                continue
            running[tile] = body["call_id"]
            print(f"[{tile}] submitted {body['call_id']}")
        if not running:
            break
        time.sleep(POLL_SECONDS)
        for tile, call_id in list(running.items()):
            status, body = http(f"{GATEWAY_URL}/run/{call_id}")
            if status != 200:
                continue
            results[tile] = body
            spent += float(body.get("cost_usd") or 0)
            print(f"[{tile}] {body.get('status')} "
                  f"{body.get('seconds', 0):.0f}s ${body.get('cost_usd', 0):.3f}")
            del running[tile]

    ok_tiles = [t for t in tiles if results.get(t, {}).get("status") == "ok"]
    print(f"tiles done: {len(ok_tiles)}/{len(tiles)} ok; spend ${spent:.2f}")
    if not ok_tiles:
        return 1

    exp_dirs = ",".join(f"/runs/{final_id}/{final_id}-nb-{t}" for t in ok_tiles)
    merge_code = (MERGE_RUN_PY
                  .replace("@@EXP_DIRS@@", exp_dirs)
                  .replace("@@DEDUP_VOXEL@@", str(args.dedup_voxel)))
    stage_script(final_id, f"{final_id}-merge", merge_code, work)
    status, body = submit(final_id, f"{final_id}-merge", args.merge_gpu,
                          [ok_tiles[0]], max(args.timeout, 1800))
    if status != 200 or "call_id" not in body:
        print(f"merge submit failed: {body}")
        return 1
    print(f"merge submitted {body['call_id']}")
    merge_result = poll(body["call_id"], args.timeout)
    spent += float(merge_result.get("cost_usd") or 0)
    print(f"merge: {merge_result.get('status')} "
          f"{merge_result.get('seconds', 0):.0f}s; total ${spent:.2f}")
    print((merge_result.get("stdout_tail") or "")[-2000:])
    print(f"outputs: {merge_result.get('outputs', [])}")
    print(f"merged outputs at {RUNS_VOLUME}:{final_id}/{final_id}-merge/out/")
    write_summary(final_id, {
        "mode": "merge-fallback", "tiles": tiles, "ok_tiles": ok_tiles,
        "per_tile": results, "merge": merge_result,
        "ok": merge_result.get("status") == "ok", "cost_usd": spent}, work)
    return 0 if merge_result.get("status") == "ok" else 1


def run() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--method", default="",
                    help="agent_id/exp_id on zerosearch-runs (default: champion)")
    ap.add_argument("--method-dir", default="", help="local dir with run.py instead")
    ap.add_argument("--node", default="", help="tiles.json tree node (e.g. node-0009)")
    ap.add_argument("--tiles", default="", help="comma tile ids (overrides --node/--n-tiles)")
    ap.add_argument("--n-tiles", type=int, default=4)
    ap.add_argument("--seed-tile", default="")
    ap.add_argument("--gpu", default="A100-80GB",
                    help="gpu for the full run (A100-80GB/H100 allowed)")
    ap.add_argument("--parallel", type=int, default=MAX_PARALLEL,
                    help="merge-fallback only")
    ap.add_argument("--budget", type=float, default=40.0)
    ap.add_argument("--timeout", type=int, default=7200)
    ap.add_argument("--id", default="")
    ap.add_argument("--render-gpu", default="L4")
    ap.add_argument("--merge-gpu", default="L4")
    ap.add_argument("--dedup-voxel", type=float, default=0.25)
    ap.add_argument("--merge-fallback", action="store_true",
                    help="per-tile runs + our merge instead of one full run")
    ap.add_argument("--dev-test", action="store_true",
                    help="baseline method, 3 adjacent dev tiles, 1 L4, $5 cap")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.dev_test:
        args.gpu, args.parallel = "L4", min(args.parallel, 2)
        args.budget = min(args.budget, 5.0)
        args.method_dir = args.method_dir or BASELINE_DIR
        if not args.node and not args.tiles:
            args.n_tiles = 3
    args.parallel = min(args.parallel, MAX_PARALLEL)

    final_id = args.id or f"final-{int(time.time())}"
    work = tempfile.mkdtemp(prefix="finalrun-")
    tiles_json = json.load(open(vol_get(DATA_VOLUME, "tiles/tiles.json", work)))
    dev_only = hidden_tiles(work)
    tiles = pick_tiles(tiles_json, args.node, [t for t in args.tiles.split(",") if t],
                       args.n_tiles, args.seed_tile, dev_only)
    mode = "merge-fallback" if args.merge_fallback else "single full run"
    print(f"final run {final_id}: tiles={tiles} gpu={args.gpu} "
          f"budget=${args.budget} mode={mode}")

    if "/" in args.method:
        agent_m, exp_m = args.method.split("/", 1)
    else:
        agent_m = exp_m = None
    method_dir = args.method_dir or fetch_method(agent_m, exp_m, work)
    if args.dry_run:
        print(f"dry-run: would run {sorted(os.listdir(method_dir))} "
              f"({' + per-tile + merge' if args.merge_fallback else 'one run, all tiles'})")
        return 0

    if args.merge_fallback:
        return run_merge_fallback(final_id, method_dir, tiles, args, work)
    return run_full(final_id, method_dir, tiles, args, work)


if __name__ == "__main__":
    sys.exit(run())
