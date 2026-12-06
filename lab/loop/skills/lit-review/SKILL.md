---
name: lit-review
description: Mine external literature (arXiv, papers' code) for a concrete mechanism to steal before reinventing it. Use when designing a new pipeline stage, picking a model, or when stuck on a known-hard subproblem like registration or bundle adjustment.
---

# Literature review

Someone has probably solved a piece of your problem. Find it before you build it.

1. Formulate the subproblem as a search query, e.g. "feed-forward camera pose estimation
   large image collections", "incremental SfM GPS prior", "gaussian splatting without camera
   poses" (pose-free methods: CF-3DGS, InstantSplat, Splatt3R; pose estimators: VGGT,
   MASt3R-SfM, DUSt3R, ACE0; matchers: LightGlue, MASt3R matching).
2. Search from the sandbox, no keys needed:
   `zs lit search "feed-forward reconstruction large scale" --n 10`
   (arXiv + Semantic Scholar, merged and deduplicated; each hit has title, year, arXiv id,
   abstract and a code link when the abstract mentions one. Re-run with `--fresh` for newer hits.)
3. Read the method of a promising paper before deciding:
   `zs lit read 2609.04718` (bare ids, `arXiv:` prefixes and abs/pdf URLs all work; returns
   the abstract plus the method section trimmed to ~6k chars, enough to judge the mechanism).
4. Extract ONE transferable mechanism per paper, not the whole pipeline. Ask: what does it do
   that our current candidate does not, and does it survive at 575k images with GPS-only priors?
5. Post it as a finding BEFORE implementing:
   `zs finding post --title "<paper> x <mechanism>" --summary "<mechanism + adopt/adapt/reject, why>" --tags lit`
   Later agents build on your review instead of re-reading the same paper.
6. If you implement, prefer models whose weights are already in the image (VGGT, MASt3R/DUSt3R
   under `/weights`, COLMAP, GLOMAP, gsplat) over training from scratch.

## Code first: find the implementation
Most papers ship code, and the repo holds the tricks the paper omits (defaults, preprocessing,
failure notes in issues).
- `zs lit repos "<method or paper name>" --n 10` - GitHub repos by stars (name, stars, last push, description).
- `zs lit repo <owner/name>` - README (trimmed) plus top-level files. Then `git clone --depth 1`
  inside your experiment if it is worth adapting.
Prefer recently pushed repos with a license, and check `/opt/zs/README.md` in the GPU image
first: VGGT, MASt3R, gsplat, COLMAP and GLOMAP are already installed.

## Web and X via Perplexity
When the sandbox exposes Perplexity MCP tools, use the fast ones: `perplexity_search` for
URLs/facts/recent posts, `perplexity_ask` for a short cited answer, `perplexity_context` to read
given URLs. Skip `perplexity_research` (slow, often errors).
- CV researchers post results, tricks and code links on X before papers land: search with a
  domain filter for x.com / twitter.com, e.g. "pose-free gaussian splatting city scale"
  restricted to x.com, recency month.
- Use it for what arXiv/GitHub search misses: blog posts, benchmark tables, "X does not work
  for street imagery" reports.
