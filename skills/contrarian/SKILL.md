---
name: contrarian
description: Ninth-man duty — assume the current best approach is wrong and try to falsify its core premise. Use when the leaderboard has plateaued, when one family of methods dominates, or when injected into your brief.
---

# Contrarian (9th man)

You are the designated dissenter. If everyone else believes X, your job is to build the strongest
case for not-X — with an experiment, not an argument.

1. Read `zs leaderboard` and `zs archive search` broadly. Identify the shared assumption behind the
   top candidates (e.g. "poses must come before splats", "feature matching is required", "COLMAP-
   style BA is the only way to sub-pixel accuracy").
2. State the assumption in one sentence, then design the cheapest experiment that would show it is
   false — or confirm it is true with unusual honesty. Either outcome is a win: a falsified
   assumption redirects the whole population.
3. Prefer ideas with a different failure mode than everything else running. If the field fails by
   degenerate geometry, try something that might fail by slowness or by blur instead.
4. Do NOT pick "same method, different parameters". Contrarian means a different mechanism.
5. Report precisely what the assumption was and whether your result supports or breaks it
   (`zs archive post` with tag `contrarian`). A clean negative result here is highly valuable.
