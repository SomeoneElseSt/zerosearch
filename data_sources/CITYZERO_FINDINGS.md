# CityZero findings: unposed Mapillary street images → poses → Gaussian splat

Distilled from the CityZero research log (`cityzero/README.md`, Jan 17 – Oct 1 2026), plus the COLMAP mapper run of 2026-03-20 (`wip/outputs/20032026_mapper_log.txt`). Dates in brackets are the log entries the claim comes from. Where the log is silent, this file says so rather than filling the gap.

## 1. What worked (with numbers)

- **Dense discovery via recursive grid queries.** Mapillary's search API returns at most 2000 images per query, so a coarse grid silently truncates. Recursing cells until a query returns <2000 (with a floor `MIN_CELL_SIZE`) at 5,200 cells found **1,815,838** SF images; at 516,000 cells it found **3,680,480** [Mar 4]. Prior runs were at ~600k only because they never went above ~300 cells. Practical rule from the log: the *initial* cell count matters more than recursion depth; recursion stops too early in dense areas like the Financial District.
- **Pooled workers + local caching.** 40 pooled workers cut discovery from 1h30m to ~5 min [Mar 4, Mar 17]. Tarring the Sunset image subset cut a fresh-VM download from ~1h30m to 6 min + 10 min decompression [Feb 13, Mar 26].
- **Geographically bounded matching instead of exhaustive.** Spatial matching inside a box of 11,000 images proposed ~300k comparisons versus 121M for exhaustive [Jan 27].
- **Query expansion at box fringes.** Starting from ~40k pairs with >30 inliers (~130k pairs), expansion quadrupled graph density to ~600k pairs using <10M comparisons total, versus 38,000×37,999/2 = **722,038,000** for exhaustive [Jan 28]. Block size grows ~2× per round; 4,000-image blocks take ~3 s, ~3 h per round, ~10 h overall.
- **A sub-database instead of the full one.** Extracting the ~40k-image subset from the ~500 GB DB (the mapper was re-filtering 94% of it per step) made the mapper load in under an hour [Jan 31, Feb 1]. The subset DB is ~40 GB and is the unit worth backing up to B2.
- **CUDA-enabled Ceres for BA.** Without it the mapper run was projected at ~20 days [Jan 28].
- **Best mapper output ever reached: 502 registered images, 17,116 points, 659,106 observations, mean track length 38.5, mean observations/image 1,313, mean reprojection error 0.928 px** [Feb 2]. Later AMD runs reached 602/702/802/902/1002/1102/1202/1302 registered frames with increasing track length and observations, decreasing reprojection error [Feb 10, Feb 11, Feb 12].
- **Snapshotting the mapper** (`--Mapper.snapshot_path`, `model_analyzer`, resuming with `--input_path <snapshot>`) is what made progress visible at all; the on-disk binaries lagged far behind the snapshot [Feb 2].
- **Splat runs:** a 15k-iteration and a 30k-iteration SF Financial District model; the 30k model grew small internal clusters resembling parts of the training images (e.g. the Transamerica pyramid) [intro].

## 2. What failed and WHY

- **Exhaustive matching at city scale.** Physically impossible: ~600k images is ~1.8e11 pairs [Jan 17, Jan 28].
- **Incomplete download.** The first pipeline missed most of the Financial District, leaving disconnected mini-clusters; GPS coordinates were only fetched a week later, so earlier FinDi experiments were doomed by bad data, not bad algorithms [Jan 17].
- **Naively boosted match counts after query expansion.** Expand-on-expand inflates inlier counts for pairs that are *geometrically unrelated* (similar houses, parks). COLMAP then picks an arbitrary initial pair, and PnP + BA collapse because the fundamental geometry is broken [Jan 28 Update #3]. The fix attempted was stricter init thresholds plus geo-aware pair selection.
- **COLMAP pose-prior mapper.** In 6 h it registered **6 images** [Feb 1 Update #2]. Later root cause [Mar 20 Update #1]: the mapper picks the initial pair by *greatest feature match count*; GPS priors are only used in bundle adjustment, essentially for scale. It is not a geo-aware initializer.
- **GPS injection into the database** was wrong in three ways [Mar 16]: missing altitude, a Cartesian coordinate enum where the pose-prior mapper expects WGS84, and null position covariances (a zero matrix, which inverts to NaN). The later working run used a covariance of Diag(1,1,100) [mapper log, 2026-03-20], i.e. altitude intentionally ~10× looser.
- **Banners / watermarks as fake features.** The highest-inlier image pairs were pairs where a drive-by company's digital banner covers ~30% of the frame [Mar 20 Update #2]. Inlier counts without geo constraints or visual inspection are naive on data of unknown provenance. Proposed fix: purge pairs with ≥500 inliers, filter to 100–200 inliers within 50 m, and consider an ML watermark classifier.
- **Dashcam geometry.** The overwhelming majority of Mapillary SF images are dashcam footage. Because consecutive frames share nearly the same optical center, COLMAP classifies pairs as *panoramic*, which triggers a failure mode in the triangulation-angle computation and the pair is rejected [Mar 20 Update #5, Mar 21]. COLMAP also needs ≥3 camera centers not on a straight line for BA, and the successful clusters were exactly straight-line streets [Feb 2 Update #2]. High "similarity" between straight-line frames is not real geometric baseline.
- **Straight-line street topology.** Reconstruction grows one street at a time; the risk is 100 disconnected parallel street lines that never join at intersections [Feb 2]. Candidate fix: seed at a big intersection.
- **Seed-pair selection by inliers alone.** COLMAP rejected every manually supplied pair as "unsuitable for initialization" for the entire 300-minute run, ending in `Failed to create any sparse model` (38,479 images, 1,853,237 matches, correspondence graph 849 s) [mapper log 2026-03-20].
- **Mapper scaling.** 100-frame increments went 3h40m → 6h18m → 7h52m → ~6h30m steady [Feb 11, Feb 12]. An early worst-case extrapolation was 116,902 GPU-hours (~13 years, ~$234k) [Feb 11]; the later, steady figure was ~6 h × 390 × $2 ≈ **$4,680** for 40k frames. Still judged unattractive at city scale [Feb 12, Feb 16].
- **Multi-GPU attempt.** No speedup materialized; the run was killed with no snapshot, and COLMAP version drift (ONNX/schema migration) confounded the result [Feb 13].
- **Under-utilization.** Even on 160 vCPUs the mapper sat at 1–6% CPU, bottlenecked on SQLite [Feb 13].
- **Overnight "success" that was useless.** The 502-image model's cameras occupied an area smaller than a room, i.e. collapsed to one point; the polygon export had looked like a feature [Mar 16].

## 3. Mapillary's computed poses, compass, GPS accuracy

**The log never discusses Mapillary's own computed poses, SfM clusters, or compass/camera-angle metadata at all.** There is no entry, pro or con, and therefore no stated reason the user declined to use them; the pipeline only ever consumed latitude/longitude (and later altitude) from the API [Jan 17, Jan 19, Mar 16]. The nearest related statements are a general caution about "guaranteed metadata priors like GPS data" [Feb 2] and the discovery that GPS priors do not influence COLMAP's initial pair at all [Mar 20]. So: adopting Mapillary poses is an open question, not a refuted one.

Checks to run before trusting them:

1. **Unit and convention.** Confirm WGS84 lat/lon/alt and the enum COLMAP expects; the log's own bug was a Cartesian enum plus missing altitude plus zero covariance [Mar 16].
2. **Center vs. GPS track.** Overlay computed camera centers on the recorded GPS for each sequence; report per-image error in meters and the along-sequence error profile (bias vs. noise).
3. **Sequence smoothness.** Per-sequence step distance/speed and rotation-rate histograms; look for jumps, reversals, or duplicated centers (a hallmark of dashcam frames COLMAP would call panoramic) [Mar 20].
4. **Baseline / rank check.** For each sequence verify that camera centers are not collinear and that consecutive optical centers are separated by a real baseline, since collinearity kills BA [Feb 2, Mar 20].
5. **Epipolar consistency on real matches.** For matched pairs, triangulate with the Mapillary poses and measure reprojection error and angle; require inliers on static geometry after masking banners/watermarks [Mar 20].
6. **Scale and cluster stitching.** Mapillary reconstructions are locally metrically consistent at best; check scale against GPS baselines and whether adjacent clusters share images before using them as one global initialization.
7. **Intrinsics sanity.** The working DB has one camera per image (38,479 cameras for 38,479 images), model id 2 (SIMPLE_RADIAL, one radial parameter), at 1920×1080 and 2048×1024 [db_info/sample_cameras.txt]. Photos span many capture devices, so focal and distortion must be checked per device, not assumed shared.
8. **Photometric acceptance test.** The final arbiter is held-out PSNR/SSIM of the splat trained on Mapillary-seeded poses versus COLMAP-refined poses on the same subset.

## 4. Splat-training lessons

The log is thin here: only the 15k- and 30k-iteration FinDi runs are reported, with no documented densification, exposure, sky, or pruning ablations [intro]. What it does say: the polygon/point-cloud exports are only for camera placement diagnostics, and color is not meaningful there because it is minimized against the original images during Gaussian optimization [Feb 2]. Iteration count visibly changed what the model learned (the 30k model formed internal mini-representations), so 15k is not enough for this scene density.

## 5. Pitfalls

- API limits (2000 per query) silently truncate a dataset; always reconcile a discovery run against Mapillary's map view [Mar 4].
- Inlier counts are not geometry: banners, watermarks, motorcycles, and repeated façades inflate them [Mar 20].
- Expanding the match graph before mapping can make the mapper's own heuristics worse, not better [Jan 28].
- COLMAP internals matter: Ceres without CUDA (~20 days), DB re-filtering (94% waste), schema migrations on load, ONNX/version drift, and initial-pair choice by raw inlier count [Jan 28, Jan 31, Feb 13, Mar 20].
- Pose priors do not fix initialization, only BA scale [Mar 20].
- Pin the COLMAP commit; un-pinned upstream changes cost a whole multi-GPU run [Feb 13].
- RAM floor is ~60 GB for DB + images even on the 10 GB Sunset subset [Mar 26].
- Verify the "looks good" visualization against actual camera spread; a plausible ply can hide a collapsed model [Mar 16].
