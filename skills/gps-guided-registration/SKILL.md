---
name: gps-guided-registration
description: Use noisy per-image GPS as a scheduling prior — which image to register next, which pairs to try, where to seed — not just a scale constraint in BA. Use when designing or fixing the registration stage.
---

# GPS-guided registration

Every image has a noisy lat/lon (`/coordinates/download_metadata.json`, no altitude, no compass,
errors up to ~tens of metres). Prior work used GPS only for scale in bundle adjustment — the wedge
is using it to control the registration ORDER and the search space.

1. **Seed at intersections**: start reconstruction where GPS tracks cross/branch — those frames
   have the most parallax and connect streets.
2. **Closest-first registration queue**: pick the next image as the highest-match-count
   unregistered image within distance brackets (10 m, then 20 m, then 50 m) of the registered set —
   not the global best inlier count.
3. **Bound the match graph**: only attempt pairs whose GPS distance is under a threshold (~50–100 m
   accounts for noise) OR that survive a retrieval expansion step. This alone turns O(N²) matching
   into ~O(N).
4. **Treat GPS as soft**: don't hard-project cameras onto GPS points — drift is real. Use it for
   ordering, pair selection, outlier rejection (a registered camera >100 m from its GPS is suspect),
   and scale checks.
5. **Expect systematic offsets**: GPS may be consistently shifted per sequence; align per-cluster
   (similarity transform) rather than globally when checking consistency.
