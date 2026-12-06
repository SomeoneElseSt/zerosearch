---
name: retrospective
description: Analyze your own and others' finished experiment traces to find what actually caused success or failure before starting the next idea. Use in the look step, when an experiment ends, or when picking up a parent task's lineage.
---

# Retrospective

Every finished run is data. Before starting new work, extract the lesson.

1. Pull your own and related traces: `zs loop status` (your log), `zs finding list`,
   `zs task show <task_id>` and the output paths under `/runs/<agent_id>/<exp_id>/` if you are
   descended from a parent run.
2. Classify each outcome: was the failure in the idea (mechanism cannot work), the
   implementation (bug, degenerate config) or the evaluation (right method, unlucky tile)?
   Never conclude "the idea failed" when a bug is plausible - read the stdout tail first.
3. Write the ONE causal claim you now believe ("registration dies because seed pairs have <20
   degrees triangulation", "per-tile shards remove the I/O wall") and what would falsify it.
4. Post it as a finding (`zs finding post --tags retro`) so the team inherits the lesson instead
   of re-learning it.
5. Then either exploit (fix the specific cause) or explore (route around the failure class
   entirely). Do not rerun a near-identical configuration - the hub's novelty check rejects
   duplicates.
