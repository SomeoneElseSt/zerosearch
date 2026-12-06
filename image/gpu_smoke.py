"""GPU smoke test for the shared prebuilt image — one L4, all checks, then done.

    uv run modal run gpu_smoke.py

Checks (each timed): torch CUDA, gsplat rasterization, VGGT-1B forward on 8
real images, MASt3R pair inference, COLMAP GPU SIFT extraction + exhaustive
matching on 20 real images, GLOMAP mapper on them.

Images come from the cityzero-sf volume (read-only at /data); model weights
from zerosearch-weights (read-only at /weights, used via HF_HOME=/weights/hf).
"""

import json
import os
import time
import traceback

import modal

from base import base_image

APP_NAME = "zerosearch-image-gpu-smoke"
GPU = "L4"
DATA_VOLUME_NAME = "cityzero-sf"
WEIGHTS_VOLUME_NAME = "zerosearch-weights"
DATA_MOUNT = "/data"
WEIGHTS_MOUNT = "/weights"
IMAGE_DIR = f"{DATA_MOUNT}/images"
N_COLMAP_IMAGES = 20
N_VGGT_IMAGES = 8
WORK_DIR = "/tmp/gpu_smoke"

app = modal.App(APP_NAME)
data_volume = modal.Volume.from_name(DATA_VOLUME_NAME, version=2)
weights_volume = modal.Volume.from_name(WEIGHTS_VOLUME_NAME, version=2)


def _pick_images(n: int) -> list[str]:
    """Pick a tight GPS cluster of n images (real overlap), falling back to
    image_boxes tile lists, then the first shard dir."""
    import hashlib
    import json
    import pathlib
    import random

    def shard_path(name: str) -> str:
        return f"{IMAGE_DIR}/{hashlib.md5(name.encode()).hexdigest()[:2]}/{name}"

    meta_path = pathlib.Path(f"{DATA_MOUNT}/coordinates/download_metadata.json")
    if meta_path.exists():
        meta = json.loads(meta_path.read_text())
        gps = {
            f"{image_id}.jpg": (float(c["lat"]), float(c["lon"]))
            for image_id, c in meta["downloaded_ids"].items()
        }
        existing = [name for name in gps if pathlib.Path(shard_path(name)).exists()]
        if len(existing) >= n:
            seed = random.Random(7).choice(existing)
            slat, slon = gps[seed]
            nearest = sorted(
                existing,
                key=lambda nm: (gps[nm][0] - slat) ** 2 + (gps[nm][1] - slon) ** 2,
            )
            return [shard_path(nm) for nm in nearest[:n]]

    boxes = pathlib.Path(f"{DATA_MOUNT}/image_boxes")
    if boxes.is_dir():
        txts = sorted(boxes.rglob("*.txt"))
        for txt in txts:
            if txt.name == "all_images.txt":
                continue
            names = [
                line.strip()
                for line in txt.read_text().splitlines()
                if line.strip()
            ]
            if len(names) < n:
                continue
            paths = []
            for name in names:
                p = f"{IMAGE_DIR}/{hashlib.md5(name.encode()).hexdigest()[:2]}/{name}"
                if pathlib.Path(p).exists():
                    paths.append(p)
            if len(paths) >= n:
                return paths[:n]
    for shard in sorted(pathlib.Path(IMAGE_DIR).iterdir()):
        if not shard.is_dir():
            continue
        files = sorted(p for p in shard.iterdir() if p.suffix == ".jpg")
        if len(files) >= n:
            return [str(p) for p in files[:n]]
    return [str(p) for p in sorted(pathlib.Path(IMAGE_DIR).rglob("*.jpg"))[:n]]


def check_torch() -> dict:
    import torch

    return {
        "cuda_available": torch.cuda.is_available(),
        "device": torch.cuda.get_device_name(0),
        "capability": torch.cuda.get_device_capability(0),
    }


def check_gsplat() -> dict:
    import torch
    from gsplat import rasterization

    device = "cuda"
    n = 10_000
    means = torch.randn(n, 3, device=device)
    means[:, 2] = means[:, 2].abs() + 3.0  # keep in front of the camera
    quats = torch.nn.functional.normalize(torch.rand(n, 4, device=device), dim=-1)
    scales = torch.rand(n, 3, device=device) * 0.1
    opacities = torch.rand(n, device=device)
    colors = torch.rand(n, 3, device=device)
    viewmats = torch.eye(4, device=device)[None]
    ks = torch.tensor([[[100.0, 0.0, 32.0], [0.0, 100.0, 32.0], [0.0, 0.0, 1.0]]], device=device)
    render, alphas, _ = rasterization(
        means=means,
        quats=quats,
        scales=scales,
        opacities=opacities,
        colors=colors,
        viewmats=viewmats,
        Ks=ks,
        width=64,
        height=64,
    )
    return {
        "render_shape": list(render.shape),
        "nonzero_px": int((render > 0).sum().item()),
        "alpha_mean": float(alphas.mean().item()),
    }


def check_vggt(paths: list[str]) -> dict:
    import torch
    from vggt.models.vggt import VGGT
    from vggt.utils.load_fn import load_and_preprocess_images

    model = VGGT.from_pretrained("facebook/VGGT-1B").to("cuda").eval()
    images = load_and_preprocess_images(paths).to("cuda")
    dtype = torch.bfloat16 if torch.cuda.get_device_capability()[0] >= 8 else torch.float16
    with torch.no_grad(), torch.cuda.amp.autocast(dtype=dtype):
        preds = model(images)
    return {
        "n_images": images.shape[0],
        "pose_enc_shape": list(preds["pose_enc"].shape),
        "depth_shape": list(preds["depth"].shape) if "depth" in preds else None,
    }


def check_mast3r(paths: list[str]) -> dict:
    import torch
    from mast3r.model import AsymmetricMASt3R
    from dust3r.inference import inference
    from dust3r.utils.image import load_images

    model = AsymmetricMASt3R.from_pretrained(
        "naver/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric"
    ).to("cuda")
    imgs = load_images(paths[:2], size=512)
    out = inference([tuple(imgs)], model, "cuda", batch_size=1, verbose=False)
    pts = out["pred1"]["pts3d"]
    return {"pts3d_shape": list(pts.shape), "conf_mean": float(out["pred1"]["conf"].mean())}


def check_colmap_glomap(img_dir: str) -> dict:
    import sqlite3
    import subprocess

    os.makedirs(WORK_DIR, exist_ok=True)
    db = f"{WORK_DIR}/db.db"
    out_dir = f"{WORK_DIR}/sparse"
    os.makedirs(out_dir, exist_ok=True)

    def run(cmd: list[str]) -> dict:
        t0 = time.time()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
        return {
            "cmd": cmd[1],
            "s": round(time.time() - t0, 2),
            "rc": proc.returncode,
            "tail": (proc.stdout + proc.stderr)[-1500:],
        }

    egl = subprocess.run(
        "ls /usr/lib/x86_64-linux-gnu/libEGL* /usr/share/glvnd/egl_vendor.d/ 2>&1; "
        "ldconfig -p | grep -i 'egl\\|nvidia' | head -10",
        shell=True,
        capture_output=True,
        text=True,
    )
    extract = run(
        [
            "colmap",
            "feature_extractor",
            "--database_path",
            db,
            "--image_path",
            img_dir,
            "--FeatureExtraction.use_gpu",
            "1",
        ]
    )
    match = run(
        [
            "colmap",
            "exhaustive_matcher",
            "--database_path",
            db,
            "--FeatureMatching.use_gpu",
            "1",
        ]
    )
    n_kp, n_pairs = None, None
    try:
        conn = sqlite3.connect(db)
        n_kp = conn.execute("SELECT SUM(rows) FROM keypoints").fetchone()[0]
        n_pairs = conn.execute("SELECT COUNT(*) FROM two_view_geometries").fetchone()[0]
        conn.close()
    except Exception as exc:  # noqa: BLE001 - surface, don't die
        n_kp = f"FAIL: {exc}"

    # `glomap` on PATH is the image wrapper: it recreates colmap-4.x
    # pose_priors in the 3.x layout for conda glomap's static colmap 3.13,
    # then execs /opt/conda/bin/glomap-real. This run exercises that path.
    map_res = run(
        [
            "glomap",
            "mapper",
            "--database_path",
            db,
            "--image_path",
            img_dir,
            "--output_path",
            out_dir,
        ]
    )
    registered = 0
    for candidate in (f"{out_dir}/0", out_dir):
        images_bin = f"{candidate}/images.bin"
        if os.path.exists(images_bin):
            with open(images_bin, "rb") as f:
                registered = int.from_bytes(f.read(8), "little")  # uint64 num_images
            break
    return {
        "extract": extract,
        "match": match,
        "mapper": map_res,
        "keypoints": n_kp,
        "matched_pairs": n_pairs,
        "registered_images": registered,
        "egl": egl.stdout[-800:],
    }


@app.function(
    image=base_image,
    gpu=GPU,
    cpu=8,
    memory=32768,
    volumes={
        DATA_MOUNT: data_volume.with_mount_options(read_only=True),
        WEIGHTS_MOUNT: weights_volume.with_mount_options(read_only=True),
    },
    timeout=3600,
)
def gpu_smoke() -> dict:
    os.environ["HF_HOME"] = f"{WEIGHTS_MOUNT}/hf"

    import shutil

    t0 = time.time()
    results = {"gpu": GPU, "checks": {}}
    try:
        results["torch"] = check_torch()
    except Exception:
        results["torch"] = {"fatal": traceback.format_exc()[-800:]}

    paths = _pick_images(N_COLMAP_IMAGES)
    os.makedirs(WORK_DIR, exist_ok=True)
    img_dir = f"{WORK_DIR}/imgs"
    os.makedirs(img_dir, exist_ok=True)
    for p in paths:
        shutil.copy2(p, img_dir)

    for name, fn in (
        ("gsplat", check_gsplat),
        ("vggt", lambda: check_vggt(paths[:N_VGGT_IMAGES])),
        ("mast3r", lambda: check_mast3r(paths[:2])),
        ("colmap_glomap", lambda: check_colmap_glomap(img_dir)),
    ):
        t = time.time()
        try:
            out = fn()
            results["checks"][name] = {"ok": True, "s": round(time.time() - t, 2), **out}
        except Exception:
            results["checks"][name] = {
                "ok": False,
                "s": round(time.time() - t, 2),
                "error": traceback.format_exc()[-1200:],
            }
    results["total_s"] = round(time.time() - t0, 1)
    print(json.dumps(results, indent=2))
    return results


@app.local_entrypoint()
def main() -> None:
    report = gpu_smoke.remote()
    print(json.dumps(report, indent=2))
