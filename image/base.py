"""Shared prebuilt Modal image for zerosearch research agents and GPU functions.

Every Sandbox and GPU Function references `base_image`; Modal caches images by
definition, so after one build all consumers start from cache.

Model weights are deliberately NOT baked in (keeps the image small for fast
cold starts). `build.py` writes them to the `zerosearch-weights` volume instead.

Layer order: slow and stable steps first (conda COLMAP/GLOMAP, torch, gsplat
kernel compile), fast pip layers and git checkouts last.
"""

from pathlib import Path

import modal

_IMAGE_DIR = Path(__file__).resolve().parent

CUDA_BASE_IMAGE = "nvidia/cuda:12.8.1-devel-ubuntu22.04"
PYTHON_VERSION = "3.12"

CONDA_PREFIX = "/opt/conda"
# conda-forge publishes colmap/glomap/pycolmap in cpu and cuda variants;
# __cuda is faked at build time so the solver picks the cuda_129 builds.
# colmap 4.2.x conflicts with every glomap build (poselib >=2.0.5 vs <2.0.5)
# and colmap 4.1.x wants libboost 1.90 vs glomap's <1.89, so 4.0.4 is the
# newest colmap/pycolmap that coexists with glomap 1.2.0.
CONDA_OVERRIDE_CUDA = "12.9"
CONDA_PACKAGES = (
    f"python={PYTHON_VERSION}",
    "colmap=4.0.4",
    "glomap=1.2.0",
    "pycolmap=4.0.4",
)
MICROMAMBA_URL = "https://micro.mamba.pm/api/micromamba/linux-64/latest"

NODE_VERSION = "26.14.0"  # LTS; Pi runs on node

TORCH_INDEX_URL = "https://download.pytorch.org/whl/cu128"
TORCH_PACKAGES = ("torch==2.7.1", "torchvision==0.22.1")

# No GPU at image build time: list the archs we deploy on (A100 8.0,
# RTX 4090 8.6, L4/L40S 8.9, H100 9.0) so kernels compile for all of them.
TORCH_CUDA_ARCH_LIST = "8.0;8.6;8.9;9.0"
TORCH_EXTENSIONS_DIR = "/opt/torch_ext"
GSPLAT_PACKAGE = "gsplat==1.5.3"

APT_PACKAGES = (
    "build-essential",
    "bzip2",
    "ca-certificates",
    "curl",
    "ffmpeg",
    "git",
    "jq",
    "libgl1",
    "libglib2.0-0",
    "pkg-config",
    "unzip",
    "wget",
    "xz-utils",
)

PIP_PACKAGES = (
    "numpy==2.5.5",
    "scipy==1.18.1",
    "pillow==13.0.0",
    "opencv-python-headless==5.1.0.95",
    "imageio==2.38.2",
    "scikit-image==0.26.0",
    "matplotlib==3.11.2",
    "tqdm==4.70.1",
    "pandas==3.1.2",
    "pyarrow==26.0.1",
    "h5py==3.16.0",
    "open3d==0.20.0",
    "trimesh==5.2.2",
    "plyfile==1.1.5",
    "kornia==0.9.2",
    "lpips==0.1.4",
    "torchmetrics==1.9.0",
    "einops==0.8.2",
    "timm==1.0.31",
    "huggingface_hub==2.6.0",
    "requests==2.34.2",
    "httpx==0.29.0",
    "roma==1.8.0",  # DUSt3R/MASt3R dependency
    "ninja==1.13.2",  # speeds up torch cpp_extension builds
)

# Source-only packages: cloned and put on PYTHONPATH. hloc's recursive clone
# pulls LightGlue/SuperPoint; mast3r's pulls dust3r.
GIT_REPOS = (
    ("https://github.com/cvg/Hierarchical-Localization", "c13273bd0ecc", "/opt/hloc"),
    ("https://github.com/facebookresearch/vggt", "a288dd0f1478", "/opt/vggt"),
    ("https://github.com/naver/mast3r", "f5209afc300c", "/opt/mast3r"),
)
REPO_PATHS = ("/opt/hloc", "/opt/vggt", "/opt/mast3r", "/opt/mast3r/dust3r")

HF_HOME_DIR = "/opt/hf"

_base = (
    modal.Image.from_registry(CUDA_BASE_IMAGE)
    .apt_install(*APT_PACKAGES)
    .run_commands(
        f"curl -Ls {MICROMAMBA_URL} | tar -xj -C /usr/local bin/micromamba",
        f"micromamba create -y -p {CONDA_PREFIX} -c conda-forge "
        "--override-channels " + " ".join(CONDA_PACKAGES),
        "micromamba clean -afy",
        env={"CONDA_OVERRIDE_CUDA": CONDA_OVERRIDE_CUDA},
    )
    .run_commands(
        f"curl -fsSL https://nodejs.org/dist/v{NODE_VERSION}/"
        f"node-v{NODE_VERSION}-linux-x64.tar.xz | tar -xJ -C /usr/local --strip-components=1"
    )
    .env(
        {
            "PATH": (
                f"{CONDA_PREFIX}/bin:/usr/local/bin:/usr/local/cuda/bin:"
                "/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
            ),
            "CONDA_PREFIX": CONDA_PREFIX,  # lets uv treat the env as active
            "PYTHONPATH": ":".join(REPO_PATHS),
            "HF_HOME": HF_HOME_DIR,
            "TORCH_EXTENSIONS_DIR": TORCH_EXTENSIONS_DIR,
            "TORCH_CUDA_ARCH_LIST": TORCH_CUDA_ARCH_LIST,
        }
    )
    .uv_pip_install(*TORCH_PACKAGES, index_url=TORCH_INDEX_URL)
    .uv_pip_install(*PIP_PACKAGES)
    .uv_pip_install(GSPLAT_PACKAGE)
)

# gsplat ships a pure wheel; importing its backend JIT-compiles the CUDA
# kernels into TORCH_EXTENSIONS_DIR so no GPU is needed at build time.
_compiled = _base.run_commands(
    "python -c 'import gsplat.cuda._backend'",
    env={"MAX_JOBS": "16"},
)

base_image = (
    _compiled.run_commands(
        *(
            f"git clone --recursive {url} {dest} && git -C {dest} checkout {sha} "
            "&& git -C {dest} submodule update --init --recursive".format(
                url=url, sha=sha, dest=dest
            )
            for url, sha, dest in GIT_REPOS
        )
    )
    # uv is a small add-on: installing it late keeps the big earlier layers cached
    .uv_pip_install("uv==0.13.13")
    # PyPI pycolmap replaces the conda one: auditwheel-bundled libs dodge the
    # libjpeg SONAME clash between conda libs and cv2/PIL wheels. It is CPU;
    # GPU matching goes through the conda colmap CLI. lightglue is hloc's
    # required matcher (git-only, no PyPI release).
    .uv_pip_install(
        "pycolmap==4.2.1",
        "gdown==5.2.0",
        "plotly==6.5.0",
        "lightglue @ git+https://github.com/cvg/LightGlue@5a650c44",
    )
    # headless GPU SIFT: GLVND + the nvidia EGL vendor entry (driver libs are
    # injected at runtime), xvfb for tools that still want a GLX display
    .apt_install("libegl1", "xvfb")
    .run_commands(
        "mkdir -p /usr/share/glvnd/egl_vendor.d && printf '%s' "
        '\'{"file_format_version":"1.0.0","ICD":{"library_path":"libEGL_nvidia.so.0"}}\''
        " > /usr/share/glvnd/egl_vendor.d/10_nvidia.json"
    )
    # micromamba's default root prefix (/root/.local/share/mamba) is left as a
    # non-empty dir that is not a conda prefix; Modal injects uv via micromamba
    # when deploying conda-based images and that stray dir makes it abort.
    .run_commands("rm -rf /root/.local/share/mamba")
    # /opt/zs: agent-facing helpers + notes. `glomap` on PATH becomes a wrapper
    # that shims colmap-4.x pose_priors into the 3.x layout, because conda
    # glomap 1.2.0 statically links colmap 3.13 and SIGABRTs on 4.x databases.
    # The real binary stays in /opt/conda/bin as glomap-real (its RPATH is
    # $ORIGIN/../lib). See /opt/zs/README.md.
    .add_local_dir(str(_IMAGE_DIR / "zs"), "/opt/zs", copy=True)
    .run_commands(
        "chmod +x /opt/zs/glomap && mv /opt/conda/bin/glomap /opt/conda/bin/glomap-real"
        " && ln -s /opt/zs/glomap /opt/conda/bin/glomap"
    )
    # Load the gsplat binary baked above before entering PyTorch's JIT loader.
    .add_local_file(str(_IMAGE_DIR / "install_gsplat_fastpath.py"), "/opt/zs/install_gsplat_fastpath.py", copy=True)
    .run_commands("python /opt/zs/install_gsplat_fastpath.py")
    # so build.py's `from base import ...` resolves inside containers too
    .add_local_python_source("base")
)
