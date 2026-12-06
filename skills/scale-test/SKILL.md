---
name: scale-test
description: Design experiments as cheap proxies whose result predicts performance at 10x scale. Use when sizing an experiment, choosing a tile, or deciding whether a promising result is worth promoting.
---

# Scale test

Experiments must be small (a few hundred to ~1,000 images, ≤3 min GPU is the target envelope)
yet predictive of the tile → neighbourhood → district → city ladder. The final demo runs the
champion's `run.py` once with `--tiles` spanning a whole neighbourhood on a large GPU — your
method must accept many tile ids and survive that scale itself.

1. Before running, state the scaling claim: "if this works at N images it should work at 10N
   because the per-image cost is O(1)" or "...because regions stay self-contained". If you cannot
   state it, redesign until you can — a result that only works at toy scale is worthless.
2. Instrument the cost model: log wall time and GPU-seconds per registered image, per match pair,
   per iteration. The metric that matters is cost per unit of coverage, and its exponent as N
   grows. Run two sizes (e.g. 200 and 800 images) when cheap; a sub-quadratic exponent is a
   publishable finding.
3. Watch for hidden superlinear terms: pairwise matching is O(N²) unless GPS-bounded; BA is roughly
   O(N³) in naive form; disk I/O on the image Volume is capped per process (use /tiles shards and
   many reader processes, not threads).
4. A method that is 3× better at 200 images but quadratic will lose at scale. Prefer O(N) or
   O(N log N) mechanisms even when their small-scale numbers look worse.
5. Include the measured scaling numbers in `method.md` and your archive post — the orchestrator
   and verifier use them for promotion.
