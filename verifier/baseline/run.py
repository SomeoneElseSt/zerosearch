"""Baseline candidate for zerosearch — deliberately simple, meant to be beaten.

Route: farthest-point subsample by GPS -> VGGT (feed-forward poses + pointmap)
-> init Gaussians from the pointmap -> short gsplat training -> contract outputs.

Contract (gateway/app.py): invoked as
`python run.py --tiles tile-XXXX,tile-YYYY --work-dir <dir>` from the work dir,
with env ZEROSEARCH_TILES, DATA_DIR, WORK_DIR, HF_HOME set by the worker.
Writes <work-dir>/out/{splat.ply,cameras.json,method.md}.

Env overrides: ZS_SUBSAMPLE, ZS_ITERS, ZS_INIT_POINTS, ZS_VGGT.
"""

import argparse
import json
import math
import os
import sys
import tarfile
import time
from pathlib import Path

import numpy as np
import torch

DATA = Path(os.environ.get("DATA_DIR", os.environ.get("ZS_DATA", "/data")))
WEIGHTS = Path(os.environ.get("ZS_WEIGHTS", "/weights"))
IMG_DIR = Path(os.environ.get("ZS_IMAGES", "/tmp/zs_images"))
TILES_DIR = "tiles"
COORDS_PATH = "coordinates/download_metadata.json"

SUBSAMPLE = int(os.environ.get("ZS_SUBSAMPLE", "96"))
ITERS = int(os.environ.get("ZS_ITERS", "12000"))
MAX_INIT_POINTS = int(os.environ.get("ZS_INIT_POINTS", "40000"))
VGGT_MODEL = os.environ.get("ZS_VGGT", "facebook/VGGT-1B")
VGGT_WIDTH = 518  # load_and_preprocess_images resizes to 518 and center-crops
SEED = 0


def log(msg: str) -> None:
    print(f"[baseline {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def untar_tiles(tile_ids: list[str], dest: Path) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    names = []
    for tile_id in tile_ids:
        tar_path = DATA / TILES_DIR / f"{tile_id}.tar"
        with tarfile.open(tar_path) as tar:
            names.extend(m.name for m in tar.getmembers())
            tar.extractall(dest, filter="data")
    return sorted(names)


def load_gps() -> dict:
    path = DATA / COORDS_PATH
    if not path.exists():
        return {}
    meta = json.loads(path.read_text())
    return {
        f"{image_id}.jpg": (float(c["lat"]), float(c["lon"]))
        for image_id, c in meta["downloaded_ids"].items()
    }


def gps_spread_subsample(names: list[str], gps: dict, n: int) -> list[str]:
    """Farthest-point sampling over GPS so the subsample covers the tile."""
    have = [(name, gps[name]) for name in names if name in gps]
    if len(have) <= n:
        return [h[0] for h in have] or names[:n]
    pts = np.array([h[1] for h in have])
    # meters-ish: latitude ~111km/deg, lon scaled at 37.7N
    pts_m = np.stack([pts[:, 0] * 111_000.0, pts[:, 1] * 87_900.0], axis=1)
    rng = np.random.default_rng(SEED)
    chosen = [int(rng.integers(len(have)))]
    dist = np.linalg.norm(pts_m - pts_m[chosen[0]], axis=1)
    while len(chosen) < n:
        nxt = int(np.argmax(dist))
        chosen.append(nxt)
        dist = np.minimum(dist, np.linalg.norm(pts_m - pts_m[nxt], axis=1))
    return [have[i][0] for i in chosen]


def run_vggt(image_paths: list[Path]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return extrinsic w2c [S,3,4], intrinsic [S,3,3], world pts [S,H,W,3], conf [S,H,W], imgs [S,H,W,3]."""
    if (WEIGHTS / "hf").exists():
        os.environ["HF_HOME"] = str(WEIGHTS / "hf")
    from vggt.models.vggt import VGGT
    from vggt.utils.load_fn import load_and_preprocess_images
    from vggt.utils.pose_enc import pose_encoding_to_extri_intri

    device = "cuda"
    model = VGGT.from_pretrained(VGGT_MODEL).to(device).eval()
    images = load_and_preprocess_images([str(p) for p in image_paths]).to(device)
    log(f"vggt input {tuple(images.shape)}")
    with torch.no_grad(), torch.autocast(device, dtype=torch.bfloat16):
        preds = model(images[None])
    extrinsic, intrinsic = pose_encoding_to_extri_intri(
        preds["pose_enc"], images.shape[-2:]
    )
    ext = extrinsic[0].float().cpu().numpy()
    intr = intrinsic[0].float().cpu().numpy()
    pts = preds["world_points"][0].float().cpu().numpy()
    conf = preds["world_points_conf"][0].float().cpu().numpy()
    imgs = images.permute(0, 2, 3, 1).cpu().numpy()  # [S,H,W,3] in [0,1]
    del model, preds
    torch.cuda.empty_cache()
    return ext, intr, pts, conf, imgs


def rotmat_to_qvec(R: np.ndarray) -> list[float]:
    """3x3 rotation -> quaternion (w,x,y,z), COLMAP convention."""
    t = np.trace(R)
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        w, x, y, z = 0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        w, x, y, z = (R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        w, x, y, z = (R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        w, x, y, z = (R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s
    q = np.array([w, x, y, z])
    return (q / np.linalg.norm(q)).tolist()


def est_nn_dist(p: np.ndarray) -> float:
    """Typical spacing between DISTINCT clusters via a sampled query.

    Dashcam bursts produce near-duplicate points, so the median nn distance
    is ~0; a high quantile captures spacing between genuinely different
    surface points.
    """
    rng = np.random.default_rng(SEED)
    ref = p[rng.choice(len(p), min(20000, len(p)), replace=False)]
    q = p[rng.choice(len(p), 2000, replace=False)]
    d = np.sqrt(((q[:, None, :] - ref[None, :, :]) ** 2).sum(-1).min(1))
    return float(np.quantile(d, 0.75))


def init_gaussians(pts: np.ndarray, conf: np.ndarray, imgs: np.ndarray):
    flat_pts = pts.reshape(-1, 3)
    flat_col = imgs.reshape(-1, 3)
    flat_conf = conf.reshape(-1)
    finite = np.isfinite(flat_pts).all(axis=1)
    thresh = np.quantile(flat_conf[finite], 0.5)
    keep = finite & (flat_conf >= thresh)
    p, c, cf = flat_pts[keep], flat_col[keep], flat_conf[keep]
    log(f"init pool {len(p)} points (conf>={thresh:.3f})")
    if len(p) > MAX_INIT_POINTS:
        idx = np.random.default_rng(SEED).choice(len(p), MAX_INIT_POINTS, replace=False)
        p, c, cf = p[idx], c[idx], cf[idx]
    # seed opacity from VGGT point confidence: confident geometry starts solid
    op_init = np.clip(cf / np.quantile(cf, 0.95), 0.0, 1.0) * 0.85 + 0.10
    # splat radius ~ half the typical spacing: tiles the surface instead of
    # stacking thousands of translucent layers per pixel
    scale_init = max(est_nn_dist(p) * 0.5, 0.004)
    log(f"scale init {scale_init:.4f} (nn spacing)")
    return (torch.from_numpy(p).float().cuda(), torch.from_numpy(c).float().cuda(),
            torch.from_numpy(op_init).float().cuda(), float(scale_init))


def w2c_viewmat(ext: np.ndarray) -> torch.Tensor:
    m = np.eye(4, dtype=np.float32)
    m[:3] = ext
    return torch.from_numpy(m[None]).cuda()


def train_splat(ext, intr, imgs, init_pts, init_cols, init_opac, scale_init):
    from gsplat import rasterization

    S, H, W, _ = imgs.shape
    gt = torch.from_numpy(imgs).float().cuda()  # [S,H,W,3]

    means = torch.nn.Parameter(init_pts)
    quats = torch.nn.Parameter(
        torch.tensor([[1.0, 0, 0, 0]], device="cuda").repeat(len(init_pts), 1)
    )
    scales_log = torch.nn.Parameter(
        torch.full((len(init_pts), 3), math.log(scale_init), device="cuda")
    )
    opac_logit = torch.nn.Parameter(torch.logit(init_opac.clamp(1e-3, 0.999)))
    colors_logit = torch.nn.Parameter(torch.logit(init_cols.clamp(1e-4, 1 - 1e-4)))

    params = [
        {"params": [means], "lr": 3e-3, "name": "means"},
        {"params": [scales_log], "lr": 1e-2, "name": "scales"},
        {"params": [quats], "lr": 5e-3, "name": "quats"},
        {"params": [opac_logit], "lr": 1e-1, "name": "opac"},
        {"params": [colors_logit], "lr": 5e-3, "name": "colors"},
    ]
    opt = torch.optim.Adam(params)

    order = np.random.default_rng(SEED).permutation(S)
    for step in range(ITERS):
        i = order[step % S]
        view = w2c_viewmat(ext[i])
        K = torch.from_numpy(intr[i][None]).float().cuda()
        render, _, _ = rasterization(
            means=means,
            quats=quats / quats.norm(dim=-1, keepdim=True),
            scales=torch.exp(scales_log),
            opacities=torch.sigmoid(opac_logit),
            colors=torch.sigmoid(colors_logit),
            viewmats=view,
            Ks=K,
            width=W,
            height=H,
            sh_degree=None,
        )
        loss = (render[0] - gt[i]).abs().mean() + 0.2 * (render[0] - gt[i]).pow(2).mean()
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        if step % 250 == 0 or step == ITERS - 1:
            log(f"iter {step}/{ITERS} loss {loss.item():.4f}")
    return means.detach(), quats.detach(), scales_log.detach(), opac_logit.detach(), torch.sigmoid(colors_logit.detach())


def save_ply(path: Path, means, quats, scales_log, opac_logit, rgb) -> int:
    """Standard Inria 3DGS .ply (f_dc from rgb; f_rest zeros; raw logits/logs)."""
    from plyfile import PlyData, PlyElement

    n = means.shape[0]
    m = means.cpu().numpy()
    q = (quats / quats.norm(dim=-1, keepdim=True)).cpu().numpy()
    s = scales_log.cpu().numpy()
    o = opac_logit.cpu().numpy()
    dc = ((rgb.cpu().numpy() - 0.5) / 0.28209479177387814).astype(np.float32)

    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2"]
    names += [f"f_rest_{i}" for i in range(45)]
    names += ["opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    arr = np.zeros(n, dtype=[(name, "f4") for name in names])
    arr["x"], arr["y"], arr["z"] = m[:, 0], m[:, 1], m[:, 2]
    arr["f_dc_0"], arr["f_dc_1"], arr["f_dc_2"] = dc[:, 0], dc[:, 1], dc[:, 2]
    arr["opacity"] = o
    arr["scale_0"], arr["scale_1"], arr["scale_2"] = s[:, 0], s[:, 1], s[:, 2]
    arr["rot_0"], arr["rot_1"], arr["rot_2"], arr["rot_3"] = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    PlyData([PlyElement.describe(arr, "vertex")]).write(path)
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiles", required=True)  # comma-separated tile ids
    ap.add_argument("--work-dir", default=os.environ.get("WORK_DIR", "/work"))
    args = ap.parse_args()
    tile_ids = [t for t in args.tiles.split(",") if t]
    work = Path(args.work_dir)
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    names = untar_tiles(tile_ids, IMG_DIR)
    log(f"untarred {len(names)} images from {tile_ids}")

    gps = load_gps()
    subset = gps_spread_subsample(names, gps, SUBSAMPLE)
    log(f"subsampled {len(subset)} images (GPS farthest-point)")
    image_paths = [IMG_DIR / n for n in subset]

    ext, intr, wpts, conf, imgs = run_vggt(image_paths)
    log(f"vggt: {ext.shape[0]} poses")

    cameras = {}
    for i, name in enumerate(subset):
        R, t = ext[i, :3, :3], ext[i, :3, 3]
        cameras[name] = {
            "qvec": rotmat_to_qvec(R),
            "tvec": t.tolist(),
            "fx": float(intr[i, 0, 0]),
            "fy": float(intr[i, 1, 1]),
            "cx": float(intr[i, 0, 2]),
            "cy": float(intr[i, 1, 2]),
            "w": int(imgs.shape[2]),
            "h": int(imgs.shape[1]),
        }
    (out / "cameras.json").write_text(json.dumps(cameras))

    init_pts, init_cols, init_opac, scale_init = init_gaussians(wpts, conf, imgs)
    log(f"init gaussians {len(init_pts)}")

    means, quats, scales_log, opac, rgb = train_splat(
        ext, intr, imgs, init_pts, init_cols, init_opac, scale_init)
    n = save_ply(out / "splat.ply", means, quats, scales_log, opac, rgb)
    log(f"wrote splat.ply with {n} gaussians")

    (out / "method.md").write_text(
        "# Baseline: VGGT poses + short gsplat\n\n"
        f"- tiles: {tile_ids}\n- subsample: {len(subset)} (GPS farthest-point)\n"
        f"- VGGT {VGGT_MODEL}: poses + world points, conf>50% kept\n"
        f"- gsplat: {ITERS} iters, {n} gaussians, sh0 colors\n"
        f"- wall time: {time.time() - t0:.0f}s\n"
    )
    log(f"done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
