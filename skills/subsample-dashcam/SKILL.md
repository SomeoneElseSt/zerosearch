---
name: subsample-dashcam
description: Exploit dashcam/sequence structure — temporally adjacent frames are near-duplicates and forward motion has near-zero parallax. Use when a tile's images are mostly sequential driving footage or when registration collapses on straight streets.
---

# Subsample dashcam

Most of this dataset is forward-facing dashcam frames in straight lines. That is both a hazard
(near-zero triangulation angle → COLMAP degenerates or rejects) and an opportunity (massive
redundancy → most frames carry no new geometry).

1. Detect sequences: images from one drive are adjacent in Mapillary's capture order — check
   filename/id ordering and GPS tracks (`/coordinates/download_metadata.json` on the data volume;
   per-tile shard index gives member order).
2. Subsample aggressively for mapping: every Nth frame (try N=10) or GPS-spaced (one frame per
   ~5 m). Keep the dropped frames — they are free held-out views and densification material for
   the splat stage.
3. For seeding geometry, prefer INTERSECTION frames and frames with side-view content (higher
   parallax) over the middle of a straight stretch. A pair spanning an intersection beats any pair
   on the same straight line.
4. Straight-street clusters register as isolated "lines" — plan to connect them at intersections,
   or let a global/feed-forward method place all frames at once instead of incremental extension.
5. Beware fake inliers: banners, watermarks, and repeated facades inflate match counts. Rank
   candidate seed pairs by geometric spread of inliers across the frame, not raw inlier count.
