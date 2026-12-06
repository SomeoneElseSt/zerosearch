---
name: scale-test
description: Design experiments as cheap proxies whose result predicts performance at 10x scale. Use in the hypothesis step, when sizing an experiment, choosing a tile, or deciding whether a promising result is worth promoting.
---

# Scale test

Experiments must be small (a few hundred to ~1,000 images, under ~3 min of GPU is the target)
yet predictive of the tile -> neighbourhood -> district -> city ladder. The final demo runs the
champion `run.py` once with `--tiles` spanning a whole neighbourhood on a large GPU, so your
method must accept many tile ids and survive that scale itself.

1. Before running, state the scaling claim: "if this works at N images it should work at 10N
   because per-image cost is O(1)" or "...because regions stay self-contained". If you cannot
   state it, redesign until you can - a result that only works at toy scale is worthless.
2. Instrument the cost model: log wall time and GPU-seconds per registered image, per match
   pair, per iteration. The metric that matters is cost per unit of coverage, and its exponent
   as N grows. Run two sizes (e.g. 200 and 800 images) when cheap; a sub-quadratic exponent is a
   finding worth posting.
3. Watch hidden superlinear terms: pairwise matching is O(N^2) unless GPS-bounded; BA is roughly
   O(N^3) naive; image Volume I/O is capped per process (use tile shards and many reader
   processes, not threads).
4. A method 3x better at 200 images but quadratic will lose at scale. Prefer O(N) or O(N log N)
   mechanisms even when their small-scale numbers look worse.
5. Put the measured scaling numbers in `out/method.md` and in your finding - the director and
   the verifier use them to promote.
