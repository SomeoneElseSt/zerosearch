---
name: retrospective
description: Analyze your own and others' finished experiment traces to find what actually caused success or failure before starting the next idea. Use when an experiment ends, when a verdict comes back, or when picking up a parent lineage.
---

# Retrospective

Every finished run is data. Before starting new work, extract the lesson.

1. Pull your own and related agents' traces: `zs events --kind experiment_finished`,
   `zs archive search <topic>`, `zs leaderboard`. Read the parent run's `method.md` and outputs
   under `/runs/<agent_id>/<exp_id>/` if you are descended from it.
2. Classify each outcome: was the failure in the idea (mechanism can't work), the implementation
   (bug, degenerate config), or the evaluation (right method, unlucky tile)? Never conclude
   "the idea failed" when a bug is plausible — check the stdout tail first.
3. Write down the ONE causal claim you now believe ("registration dies because seed pairs have
   <20° triangulation", "per-tile shards remove the I/O wall") and what would falsify it.
4. Post it as a finding (`zs archive post`, tag `retro`) so the population inherits the lesson
   rather than re-learning it.
5. Then either exploit (fix the specific cause) or explore (route around the failure class
   entirely). Do not rerun a near-identical configuration — the archive rejects near-duplicates.
