# The problem (read this before anything else)

Source: Steve's research log, `/Users/steve/Documents/Files/code/cityzero/README.md` (Jan–Oct 2026). Read it in full if you are designing experiments.

## Goal
Turn **575,450 unposed street-level Mapillary photos of San Francisco** into a beautiful **Gaussian Splat**: first a neighbourhood, then a district, then (stretch) the city. The method must be a core algorithmic improvement over COLMAP / GLOMAP / Rome-in-a-Day style pipelines — ideally an order of magnitude cheaper/faster — not a hyperparameter tweak.

## The data (on Modal Volume `cityzero-sf`)
- JPEGs at `/images/<md5(filename)[:2]>/<filename>`; repacked into spatially compact per-tile tar shards under `/tiles/` (`tiles.json` has bbox, centroid, count, parent/child tree; each tar has an `.index.json` for random member reads).
- Per-image raw GPS lat/lon only (Mapillary `geometry`, noisy, no altitude): `/coordinates/download_metadata.json`. **No EXIF, no intrinsics, no ground-truth poses, no compass.** Cameras are mixed (phones, dashcams, action cams), mostly unknown.
- Old segmentation boxes: `/image_boxes/` (ne/nw/se/sw/fringes). Sunset District is the densest, best-covered area; the Financial District is patchy in this download.

## What has been tried and why it failed (from the log)
1. **Exhaustive matching is hopeless** (722M pairs for 38k images). GPS-bounded spatial matching + query expansion cut it to <10M pairs with ~4× graph density. Matching is roughly solved; **mapping (registration + BA) is the wall.**
2. **COLMAP incremental mapper** on a 38k-image Sunset subset: ~6 h per +100 registered images on 20 cores → years for a neighbourhood. 160-vCPU box sat at 1–6% utilisation (single-threaded stalls, SQLite I/O, schema migrations). A 500-image "success" turned out degenerate: all cameras stacked in a room-sized volume.
3. **Initial pair selection is broken for this data**: COLMAP picks the pair with most inliers; top-inlier pairs were fake matches (digital banners/watermarks covering ~30% of a frame, a high-contrast motorcycle outfit). Query expansion inflated inlier counts so far-apart look-alike images (similar houses/parks) were chosen → broken geometry, BA collapse.
4. **Dashcam geometry**: most images are forward-facing dashcam frames in straight lines. Pure forward motion / shared centres → near-zero triangulation angle; COLMAP rejects or degenerates (needs non-collinear cameras). Straight-street clusters register as isolated "lines" that may never connect at intersections.
5. **Pose-prior (GPS) mapper** only uses GPS for scale in BA, not for choosing which images to register. GPS injection bugs (no altitude, wrong coordinate enum, null covariances) were fixed; still a dead end.
6. Big SQLite DBs (420 GB matches) make every library step I/O-bound.

## Steve's conclusions / hypotheses worth testing
- Some form of **spatial clustering into self-contained regions** is necessary; reconstruct regions independently and merge (also enables updating one area).
- Two things need 1–2 orders of magnitude over SOTA: **feature matching** and **iterative self-contained reconstruction**.
- Use GPS to choose *what to register next* (closest + highest-inlier within 10/20/50 m brackets), not just for scale. Seed at intersections.
- Filter banners/watermarks/fake matches; be careful trusting metadata priors.
- Subsample sequential dashcam frames (every Nth) — redundancy is huge.
- Build from small malleable primitives (`extract_features`, `match_features`, `compare_geometries`), not monolithic libraries.
- Idea in the log: many mini-mappers spawned and connected iteratively ("fluid along roads").
- Feed-forward pose models (VGGT, MASt3R/DUSt3R, etc.) were never tried — fair game, as is training/fine-tuning anything.

## What "good" means
A splat that **looks like the real street** from viewpoints a person would take, covering as much of the tile as possible, produced with far less compute than an incremental mapper. Judged by the verifier (see ARCH.md): binary LLM vision judgements on renders it makes itself, A-vs-B comparisons, plus code sanity floors (coverage, non-degenerate camera layout). **No ground-truth poses exist**, so there is no pose-error metric.

## Hard constraints
- All compute on Modal. ≤8 GPUs at once across the whole system (plan cap 10). $30 per agent.
- Experiments must be small: proxy tiles of a few hundred to ~1,000 images, ideally ≤3 min of GPU. Winners get promoted up the ladder (tile → neighbourhood → district → city) and re-run by the verifier on hidden tiles.
