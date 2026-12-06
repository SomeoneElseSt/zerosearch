---
name: old-ideas-remix
description: Revive and recombine — dig up older/forgotten methods (classic SfM, Rome-in-a-Day, skeletal graphs, hierarchical SfM, visual odometry, GPS-aided BA, pre-2020 tricks) and mix two ideas from different papers into one concrete experiment. Use when modern pipelines hit a scaling wall that pre-deep-learning literature already solved.
---

# Old ideas remix

The pre-2020 literature solved exactly our scaling problems — city-scale photo collections were a
solved-sounding domain before deep learning ate the field. Those mechanisms are cheap, CPU-only,
and nobody on the leaderboard is using them. Your job: find two old mechanisms from DIFFERENT
papers and weld them into one experiment.

1. Search for candidate mechanisms, biasing pre-2020:
   `zs lit search "skeletal graph structure from motion" --n 10`
   `zs lit search "building rome in a day"`, `"hierarchical structure from motion"`,
   `"iconic scene graph summarization"`, `"visual odometry gps fusion bundle adjustment"`,
   `"hybrid sfm incremental global"`, `"vocabulary tree image clustering geolocation"`,
   `"partitioning large photo collections sfm"` — canonical names: Agarwal/Frahm (Rome in a Day),
   Snavely skeletal graphs, Ni/Dellaert (hyper-SfM), Havlena/Torii, Bhowmick GPS-SfM, Gherardi.
   Old papers have no arXiv HTML — `zs lit read` falls back to abstract; chase citations via a
   second `zs lit search` on the technique name.
2. `zs lit read <arxiv_id>` on each candidate. Write down the ONE mechanism per paper, in one
   sentence each (e.g. "reconstruct only a skeletal subset, then leaf-node localization for the
   rest" / "cluster by iconic images before any matching").
3. Design the remix: mechanism A handles the stage our pipeline is dying on (matching breadth,
   seed selection, degenerate geometry, BA cost), mechanism B handles a different stage. The two
   papers must be different — same-paper stacking doesn't count. Be concrete: which tile, what
   code, what changes vs. the current candidate, expected cost.
4. BEFORE implementing, post a `finding` citing BOTH papers (title + arXiv id each) and the
   proposed combination:
   `zs archive post --title "remix: <paper A> x <paper B>" --summary "..." --tags lit,remix`
5. Then implement the cheapest version: one dev tile, stdlib/COLMAP pieces where possible, no GPU
   unless the remix truly needs it. The old methods' point is that they are cheap — if your remix
   needs an H100, you remixed wrong.
6. Post the outcome `finding` either way; a "this pair doesn't weld" result with reasons is a real
   contribution — it removes a whole combinatorial family for later agents.
