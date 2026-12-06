"""Diagnose glomap's Database::Open crash on a colmap 4.0.4 database.

    uv run modal run glomap_probe.py

The conda glomap 1.2.0 statically links colmap 3.13.x while our colmap CLI is
4.0.4. This probes what exactly breaks when glomap opens a 4.x-written db.
"""

import os
import time
import traceback

import modal

from base import base_image

DATA_MOUNT = "/data"
WORK_DIR = "/tmp/glomap_probe"
TAIL = 6000

app = modal.App("zerosearch-glomap-probe")
data_volume = modal.Volume.from_name("cityzero-sf", version=2)


def run(cmd, timeout=300):
    import subprocess

    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return {
        "cmd": " ".join(cmd[:2]),
        "s": round(time.time() - t0, 2),
        "rc": p.returncode,
        "tail": (p.stdout + p.stderr)[-TAIL:],
    }


def db_info(path):
    import sqlite3

    conn = sqlite3.connect(path)
    uv = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    }
    conn.close()
    return {"user_version": uv, "tables": tables}


@app.function(
    image=base_image,
    cpu=4,
    memory=16384,
    volumes={DATA_MOUNT: data_volume.with_mount_options(read_only=True)},
    timeout=1800,
)
def probe() -> dict:
    import pathlib
    import shutil
    import sqlite3

    os.makedirs(WORK_DIR, exist_ok=True)
    out = {"steps": {}}

    # 4 real images (CPU SIFT is fine for a db-open probe)
    img_dir = f"{WORK_DIR}/imgs"
    os.makedirs(img_dir, exist_ok=True)
    imgs = sorted(pathlib.Path(f"{DATA_MOUNT}/images").rglob("*.jpg"))[:4]
    for p in imgs:
        shutil.copy2(p, img_dir)

    db = f"{WORK_DIR}/db.db"
    out["env"] = run(
        [
            "sh",
            "-c",
            "which colmap glomap; ldd $(which glomap) | grep -i 'colmap\\|sqlite'; "
            "colmap -h 2>&1 | head -2; glomap -h 2>&1 | head -3",
        ]
    )
    out["steps"]["extract"] = run(
        [
            "colmap",
            "feature_extractor",
            "--database_path",
            db,
            "--image_path",
            img_dir,
            "--FeatureExtraction.use_gpu",
            "0",
        ]
    )
    out["steps"]["match"] = run(
        [
            "colmap",
            "exhaustive_matcher",
            "--database_path",
            db,
            "--FeatureMatching.use_gpu",
            "0",
        ]
    )
    out["db_before"] = db_info(db)
    out["steps"]["glomap_orig"] = run(
        [
            "glomap",
            "mapper",
            "--database_path",
            db,
            "--image_path",
            img_dir,
            "--output_path",
            f"{WORK_DIR}/out1",
        ]
    )

    # Variant A: force user_version to 3900 (what colmap 3.13 writes on open)
    db_a = f"{WORK_DIR}/db_a.db"
    shutil.copy2(db, db_a)
    conn = sqlite3.connect(db_a)
    conn.execute("PRAGMA user_version=3900")
    conn.commit()
    conn.close()
    out["steps"]["glomap_uv3900"] = run(
        [
            "glomap",
            "mapper",
            "--database_path",
            db_a,
            "--image_path",
            img_dir,
            "--output_path",
            f"{WORK_DIR}/out2",
        ]
    )

    # Variant B: 3.13 expects pose_priors keyed by image_id; 4.x uses
    # (pose_prior_id, corr_*). Recreate it in the 3.13 layout (empty).
    db_b = f"{WORK_DIR}/db_b.db"
    shutil.copy2(db, db_b)
    conn = sqlite3.connect(db_b)
    conn.execute("DROP TABLE pose_priors")
    conn.execute(
        "CREATE TABLE pose_priors"
        "   (image_id                   INTEGER  PRIMARY KEY  NOT NULL,"
        "    position                   BLOB,"
        "    coordinate_system          INTEGER               NOT NULL,"
        "    position_covariance        BLOB,"
        "    FOREIGN KEY(image_id) REFERENCES images(image_id) ON DELETE "
        "CASCADE);"
    )
    conn.commit()
    conn.close()
    out["steps"]["glomap_shim"] = run(
        [
            "glomap",
            "mapper",
            "--database_path",
            db_b,
            "--image_path",
            img_dir,
            "--output_path",
            f"{WORK_DIR}/out3",
        ]
    )

    out["db_after"] = db_info(db)
    return out


@app.local_entrypoint()
def main():
    try:
        result = probe.remote()
    except Exception:
        traceback.print_exc()
        return
    import json

    print(json.dumps(result, indent=2, default=str))
