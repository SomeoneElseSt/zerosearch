# Worker setup (Pi sandbox)

You are in the **Pi sandbox**: a CPU box for thinking, reading data, writing code
and running small analyses. GPU experiments run in the separate GPU image via
`zs experiment run` (torch, COLMAP, GLOMAP, gsplat, VGGT live there, not here).

## Preinstalled (no per-worker install)

- Python 3.12 with `numpy`, `scipy`, `pillow`, `matplotlib`
- `git`, `ripgrep`, `curl`, `jq`-free but `python -c` covers it
- Worker helpers: `/opt/pi/worker/worker_tools.py`
- `zs` CLI on PATH

Do **not** `pip install` torch / colmap / gsplat here: they are not in this image
and never will be. Write the experiment, run it through the gateway, read its
outputs from `/runs`.

## Worker helpers

```python
import sys; sys.path.insert(0, "/opt/pi/worker")
import worker_tools as wt

wt.load_meta(ids)          # {image_id: raw Mapillary record}
wt.load_cluster(cid)       # {cluster, reconstructions:[{shots, cameras, reference_lla, P, C}]}
wt.load_img2shot(ids)      # {image_id: [cluster, rec, shot_key]}
wt.load_mesh(iid)          # (V, F) local mesh or None
wt.load_detections(iid)    # MVT polygons
wt.tiles(); wt.tile("tile-0097"); wt.tile_ids()
wt.tile_index("tile-0097") # image ids in tar order
wt.gps()                  # {image_id: (lat, lon)}
wt.shot_R(shot); wt.shot_center(shot); wt.shot_c2w(shot); wt.shot_w2c(shot)
wt.lla_to_enu(lat, lon, alt, ref_lla); wt.shot_enu(shot, ref_lla)
wt.cluster_shots(cluster); wt.camera(cam)
```

Conventions (from `/data/mapillary_meta/loader.py`):
`shot["R"]` is Rodrigues **cam→world**, `shot["t"]` is world→camera translation,
so the camera center is `C = -R.T @ t`. Cluster frames are topocentric, anchored
by `reconstruction["reference_lla"]` (`{latitude, longitude, altitude}`).
Intrinsics live in `reconstruction["cameras"][shot["cam"]]`.
Raw GPS is `/data/coordinates/download_metadata.json` (lat/lon only, no altitude).
Mapillary `computed_geometry` is SfM-refined and usually better than raw GPS.

## Data and runs

- `/data` (read-only): `tiles/` (`tiles.json`, `tile-XXXX.tar`, `.index.json`),
  `coordinates/download_metadata.json`, `images/`, `mapillary_meta/`.
- `/runs` (shared, read-write): your work dir is `/runs/<your_agent_id>/`.
  One experiment = `/runs/<your_agent_id>/<exp_id>/run.py`, outputs in `out/`.
- Baseline: `/runs/baseline/v0/run.py` (the reference pipeline, when present).
- Previous lineages: `/runs/<other_agent_id>/<exp_id>/out/` (`method.md`,
  `summary.md`, `cameras.json`, `splat.ply`) and per-agent `orchestrator-log.jsonl`.
- Launch state: `/runs/<launch_id>/agents.json`, `orchestrator.log`.

## Submission contract

See `/opt/pi/worker/CONTRACT.md` before building a candidate.
