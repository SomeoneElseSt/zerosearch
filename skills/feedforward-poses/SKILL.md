---
name: feedforward-poses
description: Replace or bootstrap incremental SfM with feed-forward reconstruction models (VGGT, MASt3R/DUSt3R) that regress poses and geometry in one pass. Use when matching+BA is the bottleneck or when the tile fits in GPU memory.
---

# Feed-forward poses

The classic pipeline (features → matches → incremental triangulation+BA) is the wall. Feed-forward
models regress camera poses + dense geometry directly from images and were never tried on this
data.

1. Available in the experiment image: `VGGT` (`/opt/vggt`, weights on `/weights`), `MASt3R`
   (`/opt/mast3r`, includes `dust3r`), `hloc` (`/opt/hloc` for retrieval/pairs feeding them).
   Check `ls /weights` for exact checkpoint names.
2. Fit the memory wall: these models attend over all input frames — a few hundred images per pass
   is realistic, thousands is not. Chunk a tile into overlapping windows (GPS or retrieval
   adjacency), infer poses per window, then STITCH windows: shared images give relative
   similarity transforms; GPS gives global anchoring. Stitching quality is the research question.
3. VGGT outputs per-frame camera params + depth/point maps directly; MASt3R-SfM does global
   alignment of pairwise predictions. For output, convert to the candidate contract:
   `cameras.json` (qvec/tvec + intrinsics per image) and initialize the splat from the predicted
   point cloud.
4. Unknown intrinsics are fine — these models predict them; record what they guessed in
   `method.md`.
5. Compare honestly: measure registered fraction, GPU-seconds per image, and visual coherence vs
   an incremental baseline. Speed alone is not the win — poses that survive the verifier's render
   is.
