"""Force-build the shared image, smoke-test it on CPU, fetch model weights.

Run from zerosearch/image:

    uv run modal run build.py

Building runs the whole image recipe (conda SfM tools, torch, gsplat kernel
compile, git checkouts). `smoke` then boots a CPU container on the finished
image and verifies every package/CLI. `fetch_weights` downloads VGGT, MASt3R
and DUSt3R weights onto the `zerosearch-weights` volume (kept out of the image
so cold starts stay fast).

No GPU anywhere: Modal currently refuses GPU deploys until billing is added.
"""

import importlib
import json
import os
import shutil
import subprocess
import sys

import modal

from base import HF_HOME_DIR, base_image

APP_NAME = "zerosearch-image"
WEIGHTS_VOLUME_NAME = "zerosearch-weights"
WEIGHTS_MOUNT = "/weights"
SMOKE_CPU = 4
SMOKE_MEMORY_MIB = 16384
FETCH_TIMEOUT_SECONDS = 7200

# (module, dist name used for the version table; None = report n/a)
SMOKE_IMPORTS = (
    ("torch", "torch"),
    ("torchvision", "torchvision"),
    ("numpy", "numpy"),
    ("scipy", "scipy"),
    ("PIL", "pillow"),
    ("cv2", "opencv-python-headless"),
    ("imageio", "imageio"),
    ("skimage", "scikit-image"),
    ("matplotlib", "matplotlib"),
    ("tqdm", "tqdm"),
    ("pandas", "pandas"),
    ("pyarrow", "pyarrow"),
    ("h5py", "h5py"),
    ("open3d", "open3d"),
    ("trimesh", "trimesh"),
    ("plyfile", "plyfile"),
    ("kornia", "kornia"),
    ("lpips", "lpips"),
    ("torchmetrics", "torchmetrics"),
    ("einops", "einops"),
    ("timm", "timm"),
    ("huggingface_hub", "huggingface_hub"),
    ("requests", "requests"),
    ("httpx", "httpx"),
    ("roma", "roma"),
    ("pycolmap", "pycolmap"),
    ("lightglue", "lightglue-git"),
    ("gsplat", "gsplat"),
    ("hloc", "hloc-git"),
    ("vggt", "vggt-git"),
    ("mast3r", "mast3r-git"),
    ("dust3r", "dust3r-git"),
)

SMOKE_TOOLS = ("colmap", "glomap", "git", "ffmpeg", "jq", "node", "nvcc", "uv")

TOOL_FLAGS = {t: "-h" for t in SMOKE_TOOLS}
TOOL_FLAGS["git"] = "--version"

# Baked HF snapshots under $HF_HOME on the weights volume.
HF_MODELS = (
    "facebook/VGGT-1B",
    "naver/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric",
    "naver/DUSt3R_ViTLarge_BaseDecoder_512_dpt",
)

app = modal.App(APP_NAME)
weights_volume = modal.Volume.from_name(
    WEIGHTS_VOLUME_NAME, create_if_missing=True, version=2
)


def _tool_status(name: str) -> dict:
    path = shutil.which(name)
    if not path:
        return {"ok": False, "error": "not on PATH"}
    try:
        proc = subprocess.run(
            [name, TOOL_FLAGS[name]], capture_output=True, text=True, timeout=60
        )
        first = (proc.stdout or proc.stderr).splitlines()
        return {"ok": proc.returncode == 0, "line": first[0] if first else ""}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timed out"}


@app.function(image=base_image, cpu=SMOKE_CPU, memory=SMOKE_MEMORY_MIB, timeout=1800)
def smoke() -> dict:
    import traceback

    report = {"python": sys.version, "imports": {}, "tools": {}, "versions": {}}
    try:
        for module, dist in SMOKE_IMPORTS:
            try:
                mod = importlib.import_module(module)
                report["imports"][module] = "ok"
                report["versions"][dist] = str(getattr(mod, "__version__", "n/a"))
            except Exception as exc:  # noqa: BLE001 - report, don't fail the whole run
                cause = exc.__cause__ or exc.__context__
                report["imports"][module] = f"FAIL: {exc} | cause: {cause}"
        for tool in SMOKE_TOOLS:
            report["tools"][tool] = _tool_status(tool)
        report["torch_ext_cache"] = os.listdir(
            os.environ["TORCH_EXTENSIONS_DIR"]
        )
        report["hf_home_empty"] = not os.path.exists(
            os.path.join(HF_HOME_DIR, "hub")
        ) or not os.listdir(os.path.join(HF_HOME_DIR, "hub"))
    except Exception:  # noqa: BLE001
        report["fatal"] = traceback.format_exc()
    print(json.dumps(report))  # survives even if the return payload can't be unpickled
    return report


@app.function(
    image=base_image,
    volumes={WEIGHTS_MOUNT: weights_volume},
    cpu=2,
    memory=8192,
    timeout=FETCH_TIMEOUT_SECONDS,
)
def fetch_weights() -> dict:
    os.environ["HF_HOME"] = f"{WEIGHTS_MOUNT}/hf"
    from huggingface_hub import snapshot_download

    results = {}
    for repo in HF_MODELS:
        try:
            path = snapshot_download(repo)
            weights_volume.commit()
            size = sum(
                f.stat().st_size
                for f in __import__("pathlib").Path(path).rglob("*")
                if f.is_file()
            )
            results[repo] = {"ok": True, "path": path, "bytes": size}
        except Exception as exc:  # noqa: BLE001 - collect all failures
            results[repo] = {"ok": False, "error": str(exc)}
    return results


@app.local_entrypoint()
def main() -> None:
    report = smoke.remote()
    print(json.dumps(report, indent=2))
    print(json.dumps(fetch_weights.remote(), indent=2))
