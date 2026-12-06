---
name: orthogonal-ideas
description: Generate research directions maximally different from what the team and the findings already tried. Use before committing to an idea, when picking a new experiment, or when your plan resembles existing findings.
---

# Orthogonal ideas

Explore a region of idea-space that nobody else is covering.

1. Run `zs finding list` and `zs task list` before starting. Note which directions are taken
   (titles, tags, summaries).
2. Characterize the crowded region in one line (e.g. "everyone is tuning COLMAP's incremental
   mapper" or "all candidates use feature matching"). Your idea must differ on at least one axis:
   - **Representation**: different primitive (feed-forward poses, learned matcher, direct
     photometric alignment, per-tile global registration vs incremental).
   - **Decomposition**: different split of the problem (spatial islands, temporal chunks of a
     dashcam sequence, by camera type, by confidence).
   - **Data usage**: different signal (GPS to schedule registration not just scale, image
     content priors, sequence adjacency from filename order).
   - **Objective**: different thing optimized (registration coverage first, splat quality
     later; or jointly from the start).
3. If your top idea differs only in hyperparameters or thresholds from an existing finding,
   discard it and take the second-most-different candidate. A novel failure beats a duplicated
   success.
4. When you post a finding, tag the axis you explored so later agents can route away from it.
