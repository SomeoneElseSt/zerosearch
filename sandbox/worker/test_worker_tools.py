"""Offline checks for worker_tools pose helpers (no /data needed).

Run: uv run --with numpy python test_worker_tools.py
In the worker image: python /opt/pi/worker/test_worker_tools.py
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker_tools as wt  # noqa: E402

# Non-identity rotation (a real off-axis Rodrigues vector) + a non-trivial t.
R_VEC = [0.31, -0.52, 0.17]
T = [-184.00928089368782, 163.43412459652995, 625.2765823724636]
SHOT = {"R": R_VEC, "t": T}


def check(name, condition):
    print(f"{'ok  ' if condition else 'FAIL'} {name}")
    if not condition:
        raise SystemExit(1)


def main():
    R = wt.shot_R(SHOT)
    check("R is a rotation (orthonormal, det 1)",
          np.allclose(R @ R.T, np.eye(3), atol=1e-12) and abs(np.linalg.det(R) - 1) < 1e-12)
    check("R is not identity", not np.allclose(R, np.eye(3), atol=1e-3))

    w2c, c2w = wt.shot_w2c(SHOT), wt.shot_c2w(SHOT)
    check("w2c[:3,3] == source translation t", np.allclose(w2c[:3, 3], T))
    check("w2c[:3,:3] == R", np.allclose(w2c[:3, :3], R))
    check("c2w[:3,3] == shot_center == -R^T t",
          np.allclose(c2w[:3, 3], wt.shot_center(SHOT)) and
          np.allclose(c2w[:3, 3], -R.T @ np.asarray(T)))
    check("c2w[:3,:3] == R^T", np.allclose(c2w[:3, :3], R.T))
    check("c2w @ w2c == I", np.allclose(c2w @ w2c, np.eye(4), atol=1e-9))

    # A camera at C looking along +z (camera coords) looks along R^T[:,2] = R[2,:]
    # in world coords: the optical axis is the third ROW of R (matches the data).
    check("optical axis in world == R[2,:]", np.allclose(c2w[:3, 2], R[2, :]))

    X = np.array([10.0, -4.0, 2.0, 1.0])
    check("w2c then c2w round-trips a world point", np.allclose(c2w @ (w2c @ X), X))

    check("rodrigues(0) == I", np.allclose(wt.rodrigues([0, 0, 0]), np.eye(3)))
    axis = np.asarray(R_VEC) / np.linalg.norm(R_VEC)
    check("rodrigues axis is invariant", np.allclose(R @ axis, axis))

    gps = shot_gps_check()
    if gps is not None:
        check("camera center within 50 m of shot GPS (median)", gps < 50.0)
    else:
        print("skip camera-center-vs-GPS check (no /data/mapillary_meta here)")
    print("all worker_tools checks passed")


def shot_gps_check():
    """Median |C - gps| over a cached cluster, when the data volume is mounted."""
    meta = Path(wt.MAPILLARY_META)
    clusters = meta / "clusters"
    if not clusters.is_dir():
        return None
    path = sorted(clusters.glob("*.json.gz"))
    if not path:
        return None
    cluster = wt.load_cluster(path[0].stem.split(".")[0])
    errors = [np.linalg.norm(wt.shot_center(row["shot"]) - np.asarray(row["shot"]["gps"], float))
              for row in wt.cluster_shots(cluster) if row["shot"].get("gps")]
    return float(np.median(errors)) if errors else None


if __name__ == "__main__":
    main()
