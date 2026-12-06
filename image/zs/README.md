# /opt/zs — zerosearch image notes for agents

This image (`base_image` from `image/base.py`) has COLMAP 4.0.4, GLOMAP 1.2.0,
pycolmap, torch 2.7.1+cu128, gsplat 1.5.3, hloc, vggt, mast3r, dust3r.

## `glomap` is a wrapper — use it normally

`glomap` on PATH is a script that patches the db then execs the real binary
(`/opt/conda/bin/glomap-real`). Reason: conda glomap statically links colmap
3.13, which cannot open colmap 4.x databases (`pose_priors` schema changed →
SIGABRT "SQLite error: SQL logic error"). The wrapper drops `pose_priors` and
recreates it in the 3.x layout before invoking the real glomap. You do NOT
need to shim dbs yourself; never call `glomap-real` directly on a colmap-4 db.

## COLMAP 4.x CLI flags (renamed from 3.x)

- `colmap feature_extractor ... --FeatureExtraction.use_gpu 1`
- `colmap exhaustive_matcher ... --FeatureMatching.use_gpu 1`
- camera selection: `--camera_mode 0|1|2|3` (AUTO is default; 3.x
  `--ImageReader.single_camera` is gone)
- Old `SiftExtraction.*` / `SiftMatching.*` / `ImageReader.*` names fail.

## Picking overlapping images

`/data/images/<md5(filename)[:2]>/<filename>.jpg` — shard dirs are filename
hashes, so random or shard-adjacent picks almost never overlap. For SfM you
need spatially adjacent images:

- GPS cluster: read `/data/coordinates/download_metadata.json`
  (`downloaded_ids[image_id].{lat,lon}`; filename is `{image_id}.jpg`) and
  take the nearest neighbors of a seed.
- Tile lists: `/data/image_boxes/{ne,nw,se,sw,...}.txt` are quadrant lists
  (consecutive lines are still not necessarily overlapping — prefer GPS).

## Model weights

Not in the image. Mount `zerosearch-weights` at `/weights` and set
`HF_HOME=/weights/hf`. Contains facebook/VGGT-1B, MASt3R, DUSt3R checkpoints.
vggt: `vggt.utils.load_fn.load_and_preprocess_images` + `VGGT.from_pretrained`
(commit a288dd0; `load_hf` does not exist).

## Misc

- Headless GPU SIFT works: EGL/GLVND + `xvfb` are installed
  (`/usr/share/glvnd/egl_vendor.d/10_nvidia.json`).
- `pycolmap` on PyPI (CPU) shadows the conda build — for GPU-accelerated SfM
  use the `colmap`/`glomap` CLIs.
- Tools: `colmap`, `glomap`, `ffmpeg`, `jq`, `node` (26), `uv`, `git`.
