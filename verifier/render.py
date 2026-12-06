"""Splat loading + verifier-chosen flythrough rendering (gsplat, GPU).

Flythrough design (ARCH.md): paths along registered camera trajectories plus
offsets. We take camera centers, order them along the dominant spatial axis
(PCA), render `frames` views at a small lateral+vertical offset so judges see
novel-but-plausible street viewpoints. A second pass renders the champion at
the same poses for A-vs-B.
"""

from pathlib import Path

import numpy as np

RENDER_W = 960
RENDER_H = 540
POINT_CLOUD_SCALE_M = 0.05  # default splat radius for plain point-cloud plys
MAX_ANISOTROPY = 8.0  # render-time cap on splat elongation (needle streaks)


def load_splat_ply(ply_path: Path, device="cuda") -> dict:
    """Standard Inria 3DGS ply -> tensors for gsplat.rasterization."""
    import torch
    from plyfile import PlyData

    # mmap=False: plyfile memory-maps by default, and the mapping keeps the file
    # descriptor open on the volume across commit()/reload("open files preventing
    # the operation"). Read it fully instead.
    ply = PlyData.read(str(ply_path), mmap=False)["vertex"]
    n = ply.count

    def col(name, i=None):
        key = f"{name}_{i}" if i is not None else name
        # A field inside the structured ply dtype has a non-multiple-of-4 stride;
        # torch.from_numpy rejects it ("strides not a multiple of the element byte
        # size"), so copy every column into a contiguous array.
        return np.ascontiguousarray(np.asarray(ply.data[key], dtype=np.float32))

    fields = set(ply.data.dtype.names)
    means = np.stack([col("x"), col("y"), col("z")], axis=1)
    # Plain point clouds (no 3DGS fields) still get scored: small isotropic, opaque splats.
    if "scale_0" in fields:
        scales = np.stack([col("scale", i) for i in range(3)], axis=1)
    else:
        scales = np.full((n, 3), np.log(POINT_CLOUD_SCALE_M), dtype=np.float32)
    if "rot_0" in fields:
        quats = np.stack([col("rot", i) for i in range(4)], axis=1)
    else:
        quats = np.tile(np.array([1, 0, 0, 0], dtype=np.float32), (n, 1))
    opac = col("opacity") if "opacity" in fields else np.full(n, 4.0, dtype=np.float32)
    if "f_dc_0" in ply.data.dtype.names:
        dc = np.stack([col("f_dc", i) for i in range(3)], axis=1)
        rgb = np.clip(0.5 + 0.28209479177387814 * dc, 0.0, 1.0)
    else:  # plain colored point cloud fallback
        rgb = np.stack([col("red"), col("green"), col("blue")], axis=1) / 255.0

    return {
        "means": torch.from_numpy(means).to(device),
        "scales": torch.from_numpy(np.exp(scales)).to(device),
        "quats": torch.from_numpy(quats).to(device),
        "opacities": torch.from_numpy(opac).to(device),
        "colors": torch.from_numpy(rgb).to(device),
    }


def qvec_tvec_to_c2w(qvec, tvec) -> np.ndarray:
    w, x, y, z = qvec
    R = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    c2w = np.eye(4)
    c2w[:3, :3] = R.T
    c2w[:3, 3] = -R.T @ np.asarray(tvec, dtype=np.float64)
    return c2w


def matched_poses(candidate: dict, champion: dict, frames: int):
    """Estimate candidate-to-champion Sim(3) from shared source images."""
    def by_image(cameras):
        return {Path(name).stem: camera for name, camera in cameras.items()}

    candidate, champion = by_image(candidate), by_image(champion)
    common = sorted(candidate.keys() & champion.keys())
    if len(common) < 3:
        return None
    a_cameras = {name: candidate[name] for name in common}
    a = np.stack([qvec_tvec_to_c2w(c["qvec"], c["tvec"]) for c in a_cameras.values()])
    b = np.stack([qvec_tvec_to_c2w(champion[n]["qvec"], champion[n]["tvec"]) for n in common])
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        return None

    x, y = a[:, :3, 3], b[:, :3, 3]
    x_mean, y_mean = x.mean(0), y.mean(0)
    x_center, y_center = x - x_mean, y - y_mean
    variance = np.sum(x_center ** 2)
    target_variance = np.sum(y_center ** 2)
    if variance <= 1e-12 or target_variance <= 1e-12:
        return None
    cov = y_center.T @ x_center
    u, singular, vt = np.linalg.svd(cov)
    if singular[1] < 0.01 * singular[0]:
        # Shared orientations resolve the rotation about a straight street.
        u, _, vt = np.linalg.svd((b[:, :3, :3] @ a[:, :3, :3].transpose(0, 2, 1)).mean(0))
    u[:, -1] *= np.sign(np.linalg.det(u @ vt))
    rotation = u @ vt
    rotated = x_center @ rotation.T
    scale = np.sum(y_center * rotated) / variance
    residual = y_center - scale * rotated
    if scale <= 0 or np.sum(residual ** 2) > 0.15 * target_variance:
        return None

    # Use shared photo locations so both reconstructions cover the street being judged.
    order = np.argsort(x_center @ np.linalg.svd(x_center, full_matrices=False)[2][0])
    indices = order[np.linspace(0, len(order) - 1, min(frames, len(order)), dtype=int)]
    selected = {common[i]: a_cameras[common[i]] for i in indices}
    candidate_poses, intrinsics = train_poses(selected, len(selected))
    champion_poses = candidate_poses.copy()
    champion_poses[:, :3, :3] = rotation @ candidate_poses[:, :3, :3]
    champion_poses[:, :3, 3] = scale * ((candidate_poses[:, :3, 3] - x_mean) @ rotation.T) + y_mean
    return candidate_poses, champion_poses, intrinsics


def train_poses(cameras: dict, frames: int) -> tuple[np.ndarray, np.ndarray]:
    """Debug: render AT registered camera poses (known-good viewpoints).

    Returns (c2w [F,4,4], K) sampling `frames` evenly-spaced cameras with
    each camera's own intrinsics (median K scaled to RENDER_W).
    """
    cams = list(cameras.values())
    step = max(1, len(cams) // frames)
    sel = cams[::step][:frames]
    poses = np.stack([qvec_tvec_to_c2w(c["qvec"], c["tvec"]) for c in sel])
    med_w, med_h = np.median([c["w"] for c in sel]), np.median([c["h"] for c in sel])
    fx = np.median([c["fx"] for c in sel]) * RENDER_W / med_w
    fy = np.median([c["fy"] for c in sel]) * RENDER_W / med_w
    h = int(round(RENDER_W * med_h / med_w / 8) * 8)
    K = np.array([[fx, 0, RENDER_W / 2], [0, fy, h / 2], [0, 0, 1]], dtype=np.float32)
    return poses, K


def trajectory_poses(cameras: dict, frames: int, lateral_frac=0.03) -> tuple[np.ndarray, np.ndarray]:
    """Return (c2w poses [F,4,4], K [3,3]) for a flythrough along the cameras.

    Order centers by first principal component; resample `frames` evenly;
    look along the local tangent; offset laterally+up a few % of the extent.
    """
    c2ws = np.stack(
        [qvec_tvec_to_c2w(c["qvec"], c["tvec"]) for c in cameras.values()]
    )
    centers = c2ws[:, :3, 3]
    centered = centers - centers.mean(axis=0)
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    axis, up = vt[0], vt[1] if vt.shape[0] > 1 else np.array([0, 0, 1.0])
    if abs(axis[2]) > 0.9:  # mostly vertical scene: use second axis as forward
        axis = up

    order = np.argsort(centered @ axis)
    idx = np.linspace(0, len(order) - 1, min(frames, len(order))).astype(int)
    centers_sorted = centers[order][idx]
    extent = float(np.ptp(centers_sorted @ axis))
    offset_dist = extent * lateral_frac  # normalized frames: no absolute floor

    # lateral direction = up x forward, in scene coords
    lateral = np.cross(up, axis)
    lateral /= np.linalg.norm(lateral) + 1e-9

    poses = []
    for i, c in enumerate(centers_sorted):
        i0, i1 = max(i - 2, 0), min(i + 3, len(centers_sorted))
        fwd = centers_sorted[i1 - 1] - centers_sorted[i0]
        fwd = fwd - up * np.dot(fwd, up)  # project tangent off the "up" axis
        n = np.linalg.norm(fwd)
        fwd = axis if n < 1e-6 else fwd / n
        pos = c + lateral * offset_dist + up * (offset_dist * 0.3)
        right = np.cross(fwd, up)
        right /= np.linalg.norm(right) + 1e-9
        true_up = np.cross(right, fwd)
        R_wc = np.stack([right, -true_up, fwd], axis=1)  # cam x=right, y=down, z=fwd
        c2w = np.eye(4)
        c2w[:3, :3] = R_wc
        c2w[:3, 3] = pos
        poses.append(c2w)

    cams = list(cameras.values())
    # keep the cameras' aspect: scale intrinsics by W, derive H to match
    med_w = np.median([c["w"] for c in cams])
    med_h = np.median([c["h"] for c in cams])
    fx = np.median([c["fx"] for c in cams]) * RENDER_W / med_w
    fy = np.median([c["fy"] for c in cams]) * RENDER_W / med_w
    h = int(round(RENDER_W * med_h / med_w / 8) * 8)
    K = np.array([[fx, 0, RENDER_W / 2], [0, fy, h / 2], [0, 0, 1]], dtype=np.float32)
    return np.stack(poses), K


def render_poses(splat: dict, poses_c2w: np.ndarray, K: np.ndarray, device="cuda") -> np.ndarray:
    """poses_c2w [F,4,4] -> uint8 frames [F,H,W,3] (H follows K).

    One view at a time with packed=True: normalized-frame splats can carry
    scene-sized scales, and isect_tiles otherwise allocates per-tile
    intersection buffers that OOM small GPUs.
    """
    import torch
    from gsplat import rasterization

    h, w = int(K[1, 2] * 2), int(K[0, 2] * 2)
    viewmats = torch.from_numpy(np.linalg.inv(poses_c2w).astype(np.float32)).to(device)
    Ks = torch.from_numpy(K[None].astype(np.float32)).repeat(len(poses_c2w), 1, 1).to(device)
    quats = splat["quats"]
    quats = quats / quats.norm(dim=-1, keepdim=True)

    # cap anisotropy: sparse views train needle splats aligned to camera rays
    # that render as streaks from any offset viewpoint
    scales = splat["scales"]
    min_s = scales.min(dim=-1, keepdim=True).values
    scales = torch.minimum(scales, min_s * MAX_ANISOTROPY)
    # clamp pathological scales to ~5% of the scene extent
    extent = (splat["means"].max(dim=0).values - splat["means"].min(dim=0).values).max()
    scales = scales.clamp(max=float(extent) * 0.05)

    frames = []
    for i in range(len(viewmats)):
        render, _, _ = rasterization(
            means=splat["means"],
            quats=quats,
            scales=scales,
            opacities=torch.sigmoid(splat["opacities"]),
            colors=splat["colors"],
            viewmats=viewmats[i : i + 1],
            Ks=Ks[i : i + 1],
            width=w,
            height=h,
            sh_degree=None,
            packed=True,
        )
        frames.append((render.clamp(0, 1) * 255).byte().cpu().numpy())
        del render
        torch.cuda.empty_cache()
    return np.concatenate(frames, axis=0)


def faithful_pairs(splat: dict, cameras: dict, real_images: dict, n: int = 3) -> list:
    """[real | render] side-by-side uint8 strips for n registered cameras.

    Renders the splat at each camera's own pose+intrinsics; the real image is
    resized to the render dims. Used for the judge faithfulness question.
    """
    from PIL import Image

    names = [nm for nm in cameras if nm in real_images]
    if not names:
        return []
    step = max(1, len(names) // n)
    sel = names[::step][:n]
    pairs = []
    for nm in sel:
        cam = cameras[nm]
        c2w = qvec_tvec_to_c2w(cam["qvec"], cam["tvec"])
        K = np.array(
            [[cam["fx"], 0, cam["cx"]], [0, cam["fy"], cam["cy"]], [0, 0, 1]],
            dtype=np.float32,
        )
        fr = render_poses(splat, c2w[None], K)[0]
        real = np.asarray(
            Image.fromarray(real_images[nm]).resize((fr.shape[1], fr.shape[0])),
            dtype=np.uint8,
        )
        strip = np.full((fr.shape[0], 12, 3), 255, dtype=np.uint8)
        pairs.append(np.concatenate([real, strip, fr], axis=1))
    return pairs


def frames_stats(frames: np.ndarray) -> dict:
    gray = frames.mean(axis=(1, 2, 3)) / 255.0
    return {
        "mean": float(gray.mean()),
        "std": float(frames.std() / 255.0),
        "blank_frames": int((np.std(frames, axis=(1, 2, 3)) < 5).sum()),
    }
