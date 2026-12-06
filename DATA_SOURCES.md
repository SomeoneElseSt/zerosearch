# Mapillary data sources — survey + verdicts (zerosearch)

Sampled on dev tile-0097 (562 images) on 2026-12-05 with the public MLY token.
Sample renders live in `data_sources/`. Verdicts judge what the render shows,
not just coverage numbers.

| Source | Coverage (tile-0097) | Verdict | Why / what I saw | Cost @ 575k |
|---|---|---|---|---|
| computed poses (`computed_geometry`, `computed_compass_angle`, `computed_rotation`) | 100% | **FETCH ALL** | `data_sources/poses.png` — SfM-refined positions snap into clean street lines with consistent heading arrows; raw GPS same shape but visibly noisier | 5,750 batched reqs, ~30 min with parallel fan-out |
| `camera_parameters` (focal, k1, k2) | 83% | **FETCH ALL** (rides same request) | real intrinsics for 466/562 imgs; rest fall back to make/model | free (same batches) |
| `atomic_scale`, `merge_cc`, `creator`, `make`, `model`, `thumb_original_url`, `sequence`, `captured_at`, `is_pano`, `width/height`, `computed_altitude`, `compass_angle`, `geometry` | ~100% | **FETCH ALL** (free fields on same batches) | atomic_scale converts atomic-recon units to metric; merge_cc groups connected recon areas; make/model groups cameras | free |
| `sfm_cluster` blobs (OpenSfM: shots + cameras + points + reference_lla) | 100% of imgs have a cluster; ~140 clusters per tile | **SUBSET ONLY** (dev+hidden+neighbors) | `data_sources/cluster_cloud.png` — points form crisp street strips (E-W blue / N-S red-orange), shot centers line up on roads. But clusters are fragmentary (~4 imgs each) → needs cross-cluster alignment | ~140k cluster urls citywide ≈ 10-35 h → NO full crawl tonight; subset ~3-5k clusters ≈ 15-30 min |
| per-image `mesh` (protobuf: field1 fixed32 verts xyz, field2 varint tris) | 96% | **SUBSET ONLY** | `data_sources/mesh.png` — small local atomic meshes (~0.3-1.5k verts); one is a plausible street fan, another has degenerate 2.5 km spikes. Noisy vs cluster clouds | ~575k CDN fetches ≈ 17 GB, ~10-20 h → subset ~17k imgs ≈ 0.5-1 h |
| `detections` edge (`/{iid}/detections?fields=value,geometry`, MVT polygons) | ~470 dets/img, ~40 useful classes | **SUBSET ONLY** (worth it for masking) | `data_sources/masks.png` — road/sidewalk/sky/cones/poles polygons track the photo accurately; directly usable as sky/car/person masks for splat training | 575k reqs + ~75 GB JSON ≈ 25-30 h → subset ~17k ≈ 1 h |
| `map_features` (bbox query, traffic signs/poles/lights/markings) | dense: 1,626 feats in ~1 km² | **FETCH ALL SF** (cheap) | `data_sources/map_features.png` — utility poles/lights/signs trace streets cleanly; static landmarks could anchor cross-tile alignment | ~2-3k bbox calls ≈ 15 min, few MB |
| `depth` | — | **NOT AVAILABLE** | `/{id}/depth` → API error 100 (nonexisting field) | — |

## What's actually cached (as of 2026-12-05 ~21:10 PST, manifest.json)

| Path | Coverage | Status |
|---|---|---|
| `images/shard-*.jsonl.gz` | 188/512 shards ≈ 211k of 575k records | PARTIAL — parallel run died on a network drop; shards 0-16 may predate expanded fields (run `--phase repair` then `--phase images` to top up; resumable) |
| `subset_meta/cNN/shard-*.jsonl.gz` | 6,744/6,744 subset ids (dev 6 + hidden 6 tiles, image-keyed only) | COMPLETE |
| `clusters/<cid>.json.gz` | 3,347 clusters covering the subset | COMPLETE (superset — includes ~2k extra clusters fetched before scope fix) |
| `meshes/shard-*/<iid>.pb` | 5,972 meshes ≈ 89% of subset | COMPLETE for the subset |
| `detections/shard-*/<iid>.json.gz` | 6,744/6,744 subset ids | COMPLETE |
| `img2shot.jsonl.gz` | 19,353 image→shot matches | COMPLETE for cached data |
| `map_features.jsonl.gz` | — | MISSING — run `modal run meta_cache.py --phase map_features` (~15 min, ~2-3k bbox calls) if wanted |
| `loader.py`, `README.md`, `manifest.json` | on volume at `/data/mapillary_meta/` | LIVE — agents already load cluster poses via it |

## Fetch order (rerun path)

1. `images/` metadata shards — all 575,450 ids, 512 shards keyed `int(id)%512` — parallel `.map` across 8 CPU containers.
2. `subset_meta/` — same shard layout, only the subset ids (dev 6 + hidden 6 + ~12 neighbor tiles ≈ ≤30 tiles ≈ ≤17k imgs) — so heavy-source workers have cluster/mesh URLs immediately, before the full images pass lands.
3. `clusters/<cid>.json.gz` — one fetch per unique cluster id seen in the subset (deduped).
4. `meshes/shard-NNN/<iid>.pb` + `detections/shard-NNN/<iid>.json.gz` — subset ids only.
5. `map_features.jsonl.gz` — whole-SF bbox grid.
6. `finalize` — `img2shot.jsonl.gz`, `loader.py`, `README.md`, `manifest.json`.

Everything keyed by image_id / cluster_id with no tile labels, so nothing
reveals which tiles are hidden.

## Cost so far

~6,700 batched `/images` reqs (subset+partial citywide) + ~3,350 cluster
blobs + ~6,000 mesh blobs + ~6,750 detection calls + ~400 map_features calls
≈ 23k API hits, ~1.5 GB on the volume, zero errors on completed phases.
