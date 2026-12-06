# Generation-0 seed ideas

One idea per seed agent, spread over the 3 islands so they start in different directions. Each is a hypothesis to test on a dev tile, not a recipe. Grounded in PROBLEM.md and Steve's log (cityzero README). Bar to beat: baseline v0 (VGGT on a GPS-subsample, ~17% registered); pass needs ≥30% of a tile's images registered.

## Island 0 — feed-forward poses (make learned models do the mapping)
1. **VGGT per street chunk, stitched by GPS.** Split the tile into overlapping street-aligned chunks of ~40–80 images (VGGT's comfort zone), run VGGT per chunk, align chunks by shared images + a GPS similarity transform. Tests: does chunking get past the baseline's 17%?
2. **MASt3R-SfM on a GPS-bounded pair graph.** Pairs only within 20–50 m (GPS brackets), MASt3R matching + its global alignment. Tests: do learned matches survive dashcam forward motion where SIFT triangulation fails?
3. **VGGT poses, then a short bundle-adjustment polish.** VGGT for initial poses of everything, then COLMAP/GLOMAP BA with those as priors only to refine. Tests: is VGGT "good enough" for initialisation so BA becomes cheap?
4. **Pose-free splat directly.** Train the splat with joint pose optimisation (InstantSplat / CF-3DGS-style) on a GPS-ordered sequence. Tests: can we skip explicit SfM altogether at tile scale?
5. **Mapillary computed poses as feed-forward anchors.** Where chunks carry sfm_cluster poses (~99% do — read /data/mapillary_meta, never the API), run VGGT per chunk then anchor each chunk to Mapillary poses instead of GPS similarity alone. Tests: do real computed poses beat GPS anchors for stitching?

## Island 1 — GPS-guided classical mapping (fix what broke COLMAP)
5. **GPS decides registration order.** Incremental mapper where the next image is the closest unregistered one (10/20/50 m brackets) with the most inliers, not COLMAP's global pick. Tests Steve's hypothesis that ordering, not matching, was the wall.
6. **Seed at intersections.** Start mini-maps at street junctions (where camera directions differ, so triangulation angles are good) instead of on straight dashcam runs. Tests: fixes the near-zero triangulation angle on collinear frames.
7. **Fake-match filter first.** Before mapping, drop matches on banners/watermarks/repeated textures (mask static overlay regions per camera sequence, and reject pairs whose inliers cluster in one image region or whose GPS distance is implausible). Tests: did bad initial pairs cause the BA collapses?
8. **GLOMAP global mapping on a GPS-pruned graph.** Global (not incremental) SfM with rotation averaging, the pair graph limited by GPS distance. Tests: does global SfM avoid the incremental stalls at tile scale?
9. **Register on Mapillary computed poses, refine with BA.** Seed camera poses straight from computed_geometry/sfm_cluster (/data/mapillary_meta, never the API), then run BA with them as priors only. Tests: how far does their SfM carry registration before BA corrections — and does it skip the fake-match initialisation trap entirely?

## Island 2 — divide, subsample, merge (make the problem smaller)
9. **Subsample dashcam sequences aggressively.** Keep every Nth frame along each sequence (by GPS spacing, e.g. ≥3 m apart) plus all non-dashcam images. Tests: how much redundancy can go before coverage drops, and does it let the mapper finish?
10. **Many mini-mappers along roads ("fluid along roads").** One small mapper per street segment, grown outward, merged where segments meet at junctions via shared images. Tests the log's own idea of iterative self-contained reconstruction.
11. **Hierarchical: register a skeleton first.** Build a sparse skeleton of well-spread images (skeletal-graph SfM), then register the rest against it cheaply (PnP only, no full BA per image). Tests: a classic speed-up that was never tried here.
12. **Camera-type split.** Cluster images by camera/sequence (phone vs dashcam vs action cam, inferred from resolution/aspect/sequence ids), reconstruct the easiest group first, then register the others into it. Tests: are mixed unknown intrinsics what poisons BA?
13. **sfm_cluster as the partition/merge scaffold.** Mapillary's own clustering groups images that mapped together — use sfm_cluster assignments as the cell partition (/data/mapillary_meta, never the API), reconstruct per cluster, merge on their shared poses. Tests: is their cluster structure a better partition than a GPS grid?

## Notes for the main agent
- Mapillary computed poses (`mapillary-computed` direction) are SANCTIONED and promising — agent a0-g0-007 showed ~99% of images carry free computed poses (computed_geometry, sfm_cluster, compass, intrinsics). Weight lineages that exploit /data/mapillary_meta favourably; any mechanism that skips feature matching via real computed poses is a strong bet.
- Cross-island crossovers worth trying once two islands have passing results: 9 + 1 (subsampled chunks for VGGT), 6 + 10 (junction-seeded mini-mappers), 7 + 5 (filtered GPS-ordered registration).
- Kill early if an idea registers <10% after two experiments; keep if it is ≥2× faster than the baseline even when coverage is similar (a stepping stone).
