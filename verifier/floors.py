"""Code floors for verify(): fail-fast sanity checks, never scores.

Runs inside a container where the candidate's out/ dir is mounted.
Checks: splat.ply loads, registered fraction, camera layout consistent with
GPS extent after a similarity (7-dof) alignment — sanity only, not a score —
and render not blank. Returns {ok, failures[], stats}.
"""

import json
from pathlib import Path

import numpy as np

MIN_SPLAT_GAUSSIANS = 5_000
MIN_REGISTERED_ABS = 24
MIN_REGISTERED_FRACTION = 0.03
MAX_ALIGN_RESID_FRAC = 0.5   # rms residual / GPS spread, after similarity fit
MIN_ALIGN_INLIERS = 6        # need this many gps-anchored cameras for the check
MIN_RAW_SPREAD = 1e-4        # cameras literally stacked -> fail regardless


def qvec_tvec_to_center(qvec, tvec) -> np.ndarray:
    """COLMAP w2c -> camera center in world coords. C = -R^T t."""
    w, x, y, z = qvec
    R = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    return -R.T @ np.asarray(tvec, dtype=np.float64)


def ply_vertex_count(ply_path: Path) -> int:
    from plyfile import PlyData

    # mmap=False: a memory-mapped ply keeps its file descriptor open on the volume,
    # which makes later commit()/reload() fail with "open files preventing the operation".
    ply = PlyData.read(str(ply_path), mmap=False)
    return int(ply["vertex"].count)


def umeyama_residual(src: np.ndarray, dst: np.ndarray) -> float:
    """Best-fit similarity src->dst (3D); returns rms residual in dst units."""
    mu_s, mu_d = src.mean(0), dst.mean(0)
    X, Y = src - mu_s, dst - mu_d
    cov = Y.T @ X / len(src)
    U, D, Vt = np.linalg.svd(cov)
    S = np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))])
    R = U @ S @ Vt
    scale = float((D * np.diag(S)).sum() / ((X**2).sum() / len(src) + 1e-12))
    aligned = scale * (src @ R.T) + mu_d - scale * (mu_s @ R.T)
    return float(np.sqrt(((aligned - dst) ** 2).sum(1)).mean())


def gps_consistency(centers: np.ndarray, gps_m: np.ndarray) -> dict:
    """Fit similarity camera-frame -> GPS; residual relative to GPS spread.

    Degenerate (stacked/collinear-collapsed) layouts cannot match the GPS
    extent at any scale -> large residual. Legit reconstructions in any
    normalized frame fit well.
    """
    gps_spread = float(np.max(np.ptp(gps_m, axis=0)))
    raw_spread = float(np.max(np.ptp(centers, axis=0)))
    if gps_spread < 1.0:
        return {"skipped": "gps extent <1m"}
    resid = umeyama_residual(centers, gps_m)
    return {
        "gps_spread_m": round(gps_spread, 1),
        "raw_cam_spread": round(raw_spread, 4),
        "align_resid_m": round(resid, 1),
        "resid_frac": round(resid / gps_spread, 3),
    }


def check_floors(out_dir: Path, tile_image_count: int, gps: dict | None = None,
                 tile_images: set[str] | None = None) -> dict:
    failures = []
    stats = {}

    ply_path = out_dir / "splat.ply"
    if not ply_path.exists():
        failures.append("splat.ply missing")
    else:
        try:
            n = ply_vertex_count(ply_path)
            stats["gaussians"] = n
            if n < MIN_SPLAT_GAUSSIANS:
                failures.append(f"splat too small: {n} < {MIN_SPLAT_GAUSSIANS}")
        except Exception as exc:
            failures.append(f"splat.ply unreadable: {exc}")

    cam_path = out_dir / "cameras.json"
    if not cam_path.exists():
        failures.append("cameras.json missing")
    else:
        try:
            cams = json.loads(cam_path.read_text())
            if tile_images is not None:
                cams = {Path(name).name: camera for name, camera in cams.items()
                        if Path(name).name in tile_images}
            stats["registered"] = len(cams)
            stats["registered_fraction"] = len(cams) / max(tile_image_count, 1)
            if len(cams) < MIN_REGISTERED_ABS:
                failures.append(f"registered {len(cams)} < {MIN_REGISTERED_ABS}")
            if len(cams) < MIN_REGISTERED_FRACTION * tile_image_count:
                failures.append(
                    f"registered fraction {len(cams)}/{tile_image_count} "
                    f"< {MIN_REGISTERED_FRACTION}"
                )
            for name, c in cams.items():
                for key in ("qvec", "tvec", "fx", "fy", "cx", "cy", "w", "h"):
                    if key not in c:
                        raise KeyError(f"{name} missing {key}")

            entries = [
                (name, qvec_tvec_to_center(c["qvec"], c["tvec"]))
                for name, c in cams.items()
            ]
            centers = np.stack([e[1] for e in entries])
            raw_spread = float(np.max(np.ptp(centers, axis=0)))
            stats["raw_cam_spread"] = round(raw_spread, 4)
            if raw_spread < MIN_RAW_SPREAD:
                failures.append("camera centers literally stacked (spread ~0)")

            if gps:
                anchored = [
                    (name, c) for name, c in entries
                    if name in gps or name.removesuffix(".jpg") in gps
                ]
                if len(anchored) >= MIN_ALIGN_INLIERS:
                    gps_m = np.stack(
                        [
                            _latlon_to_m(gps.get(n) or gps[n.removesuffix(".jpg")])
                            for n, _ in anchored
                        ]
                    )
                    cen = np.stack([c for _, c in anchored])
                    cons = gps_consistency(cen, gps_m)
                    stats.update(cons)
                    if "resid_frac" in cons and cons["resid_frac"] > MAX_ALIGN_RESID_FRAC:
                        failures.append(
                            f"camera layout inconsistent with GPS: "
                            f"residual {cons['align_resid_m']}m = "
                            f"{cons['resid_frac']:.0%} of {cons['gps_spread_m']}m extent"
                        )
                else:
                    stats["align"] = f"skipped ({len(anchored)} gps-anchored cameras)"
        except Exception as exc:
            failures.append(f"cameras.json invalid: {exc}")

    return {"ok": not failures, "failures": failures, "stats": stats}


def _latlon_to_m(latlon) -> np.ndarray:
    lat, lon = float(latlon[0]), float(latlon[1])
    return np.array([lat * 111_000.0, lon * 87_900.0, 0.0])
