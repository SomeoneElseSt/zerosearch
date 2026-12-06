---
name: data-check
description: Decide whether the data, not the method, is the cause of a failure or ceiling - then name a concrete data change (new source, augmentation, filtering, subsampling). Use in the data step before blaming the algorithm.
---

# Data check

Bad data has already burned this project once: early Financial District experiments were doomed
by an incomplete download, not by bad algorithms. Before you tune a method, rule the data in or
out.

## 1. Ask the question with evidence
Look at the actual inputs for your tile, not at the aggregate stats:
- coverage and gaps: how many images, how dense, which streets are missing?
- metadata: GPS present/noisy, intrinsics unknown, no altitude, no compass;
- redundancy: dashcam frames repeat almost the same view every metre;
- contamination: banners, watermarks, sky, moving cars, repeated facades inflate matches;
- geometry: are camera centres collinear (straight dashcam street) or is there a real baseline?
Cite what you inspected (a count, a plot, a sample image id, a per-sequence step histogram).

## 2. If the data is the problem, pick a concrete lever
- **New source**: Mapillary's computed poses / camera_parameters / sfm_cluster / detections /
  map_features (see `DATA_SOURCES.md` for coverage, verdict and cost per source; the summary
  lives in `data_sources/CITYZERO_FINDINGS.md`). Cached under `/data/mapillary_meta/`, read with
  its `loader.py`. Prefer a source already on the volume; a fetch is a Modal job, not a local one.
- **Augmentation**: mask sky/cars/people with detections, crop banners, normalize exposure,
  use sequence order as a prior.
- **Filtering**: purge pair outliers (e.g. >=500 inliers with no geo support, 100-200 inliers
  within 50 m), drop blurry / duplicated frames, keep one camera per device.
- **Subsampling**: every Nth dashcam frame; cluster near-duplicates and keep one per cluster;
  subsample by tile to fit the proxy budget.
- **Rebalancing**: seed at intersections instead of mid-street; stratify tiles by camera type.

## 3. If the data is not the problem, say why
A reasoned "no" is a complete answer: what you checked, what it ruled out, and what that leaves
as the cause. Do not fetch a new source "just in case" - it costs volume, time and tokens.

## 4. Keep it honest
- Hold out a tile or a slice when you change data, or you are just measuring the change.
- One data change per experiment, so `look` can attribute the effect.
- If a new source changes the units or convention (WGS84 vs Cartesian, missing altitude, null
  covariance), check it before trusting it - that exact bug killed a COLMAP run.
- Post the outcome either way, tagged `data`, so nobody re-fetches what you already ruled out.
