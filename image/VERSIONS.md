# Image versions — zerosearch shared Modal image

Built 2026-12-05 via `uv run modal run build.py`. Smoke test on CPU: all imports + CLIs pass.

## Base

- `nvidia/cuda:12.8.1-devel-ubuntu22.04` (CUDA 12.8.1, nvcc present)
- Python 3.12.16 (conda-forge, `/opt/conda`)
- Node v26.14.0 (tarball, `/usr/local`)

## conda-forge (cuda_129 builds)

| Package | Version |
|---|---|
| colmap | 4.0.4 (CUDA) |
| glomap | 1.2.0 (CUDA) |
| poselib | 2.0.4 |

Note: colmap 4.0.4 is the newest that coexists with glomap 1.2.0 — colmap 4.2.x
needs poselib>=2.0.5 while every glomap build wants poselib<2.0.5, and colmap
4.1.x conflicts on libboost. `pycolmap` in conda is shadowed by the PyPI wheel
(see below).

## pip (into the conda env)

| Package | Version |
|---|---|
| torch | 2.7.1+cu128 |
| torchvision | 0.22.1+cu128 |
| gsplat | 1.5.3 (prebuilt kernels for SM 80, 86, 89, and 90 in `/opt/torch_ext/gsplat_cuda`) |
| pycolmap | 4.2.1 (PyPI wheel, CPU — GPU matching uses the colmap CLI) |
| numpy | 2.5.5 |
| scipy | 1.18.1 |
| pillow | 13.0.0 |
| opencv-python-headless | 5.1.0 |
| imageio | 2.38.2 |
| scikit-image | 0.26.0 |
| matplotlib | 3.11.2 |
| tqdm | 4.70.1 |
| pandas | 3.1.2 |
| pyarrow | 26.0.1 |
| h5py | 3.16.0 |
| open3d | 0.20.0 |
| trimesh | 5.2.2 |
| plyfile | 1.1.5 |
| kornia | 0.9.2 |
| lpips | 0.1.4 |
| torchmetrics | 1.9.0 |
| einops | 0.8.2 |
| timm | 1.0.31 |
| huggingface_hub | 2.6.0 |
| requests | 2.34.2 |
| httpx | 0.29.0 |
| roma | 1.8.0 |
| ninja | 1.13.2 |
| gdown | 5.2.0 |
| plotly | 6.5.0 |
| uv | 0.13.13 |

## git checkouts (on PYTHONPATH)

- `/opt/hloc` — cvg/Hierarchical-Localization @ c13273bd (v1.5)
- `/opt/vggt` — facebookresearch/vggt @ a288dd0f
- `/opt/mast3r` — naver/mast3r @ f5209afc (+ dust3r @ 3cc8c88c, croco @ d7de0705 submodules)
- `lightglue` — cvg/LightGlue @ 5a650c44 (pip git install)

## Model weights — on Modal Volume `zerosearch-weights` (NOT in image, keeps cold starts fast)

Mounted at `/weights`; set `HF_HOME=/weights/hf` to use.

| Repo | Size |
|---|---|
| facebook/VGGT-1B | 10.05 GB |
| naver/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric | 2.75 GB |
| naver/DUSt3R_ViTLarge_BaseDecoder_512_dpt | 2.28 GB |

## Known caveats

- GPU untested — Modal refuses GPU deploys until billing is added; no
  `with_options(gpu=...)` bypass used. gsplat kernels compiled for
  sm_80/86/89/90, GPU validation pending.
- conda `pycolmap` (CUDA) is shadowed by the PyPI wheel: importing it after
  cv2/PIL hits a libjpeg SONAME clash (`jpeg12_write_raw_data`). PyPI pycolmap
  is CPU-only; use the `colmap`/`glomap` CLIs for GPU-accelerated SfM.
- `open3d` imports fine; headless rendering untested.

## GPU smoke results (L4, 2026-12-06, `gpu_smoke.py`)

| Check | Result | Time |
|---|---|---|
| torch CUDA | pass — NVIDIA L4, cap 8.9 | — |
| gsplat rasterize (10k gaussians, 64×64) | pass | 184.6s (first call: import + kernel load) |
| VGGT-1B forward, 8 imgs | pass — pose_enc [1,8,9], depth [1,8,392,518,1] | 23.7s |
| MASt3R pair inference | pass — pts3d [1,384,512,3] | 11.1s |
| colmap GPU SIFT extract (20 imgs) | pass — 216,679 keypoints, `--FeatureExtraction.use_gpu 1` | 3.4s |
| colmap exhaustive_matcher GPU | pass — 190 verified pairs | 2.4s |
| glomap mapper | pass — registered 5/20, reconstruction exported | 4.7s |

### gsplat startup comparison (fresh L4 sandboxes, 2026-12-06)

Both runs used the same Torch and CUDA versions and rendered 1,024 Gaussians at
64 × 64. Backend import and the first synchronized render were timed separately.

| Image | Backend import | First render |
|---|---:|---:|
| Before direct loading | 124.575s | 0.079s |
| With direct loading | 0.335s | 0.148s |
| Empty cache (JIT fallback, SM 89 only) | 259.178s | 0.160s |

The new image loaded the existing binary without rewriting it and produced
nonzero RGB and alpha. A separate sandbox compiled from an empty cache through
gsplat's original JIT path and also produced nonzero RGB and alpha.

- colmap 4.x CLI flags renamed: `--FeatureExtraction.use_gpu` /
  `--FeatureMatching.use_gpu` (NOT the 3.x `SiftExtraction.*`/`ImageReader.*`).
- Image picking matters: shard dirs hash filenames, so random images don't
  overlap. Smoke now picks a GPS cluster via
  `coordinates/download_metadata.json` (`downloaded_ids` → lat/lon).
- **glomap schema shim required:** conda glomap 1.2.0 statically links colmap
  3.13 (`FETCH_COLMAP=OFF`, host dep `colmap 3.13.*`), so its
  `Database::Open` fails on colmap 4.x databases — 4.x rewrote
  `pose_priors` as `(pose_prior_id, corr_*)` but 3.13 prepares
  `SELECT ... WHERE image_id` → SIGABRT "SQL logic error". Workaround: drop
  `pose_priors` and recreate it in the 3.x layout (empty table is fine for
  plain mapping). See `check_colmap_glomap` in `gpu_smoke.py`. Verified
  end-to-end on real data.
- Anything calling `glomap` on a colmap-4-created db must apply the shim
  first (or use `colmap mapper` / build glomap from source with
  `FETCH_COLMAP=ON`).
- EGL/GLVND: `libegl1`, `xvfb`, and the nvidia vendor JSON
  (`10_nvidia.json`) are in the image; GPU SIFT works headless.

## /opt/zs (agent-facing payload, added 2026-12-06)

- `/opt/conda/bin/glomap` → symlink to `/opt/zs/glomap` (python wrapper);
  real binary `/opt/conda/bin/glomap-real`. Wrapper recreates `pose_priors`
  in the 3.x layout when the db is 4.x, so agents can't hit the SIGABRT.
- `/opt/zs/README.md` — colmap 4.x flags, GPS-cluster image picking,
  weights/HF_HOME notes. Point agent prompts/skills at this path.
