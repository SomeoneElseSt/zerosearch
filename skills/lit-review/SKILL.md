---
name: lit-review
description: Mine external literature (arXiv, papers' code) for a concrete method to steal before reinventing it. Use when designing a new pipeline stage, picking a model, or when stuck on a known-hard subproblem like registration or BA.
---

# Literature review

Someone has probably solved a piece of your problem. Find it before you build it.

1. Formulate the subproblem as a search query, e.g. "feed-forward camera pose estimation large
   image collections", "incremental SfM GPS prior", "gaussian splatting without camera poses"
   (pose-free methods exist: CF-3DGS, InstantSplat, Splatt3R; pose estimators: VGGT, MASt3R-SfM,
   DUSt3R, ACE0; matchers: LightGlue, MASt3R matching).
2. Search the literature from the sandbox — no keys needed:
   `zs lit search "feed-forward reconstruction large scale" --n 10`
   (arXiv + Semantic Scholar, merged and deduplicated; results carry title, year, arXiv id,
   abstract, and a code link when the abstract mentions one. Cached; re-run with `--fresh` for
   newer hits.)
3. Read the method of any promising paper before deciding:
   `zs lit read 2609.04718` (accepts bare ids, `arXiv:` prefixes, and abs/pdf URLs; returns the
   abstract plus the method section trimmed to ~6k chars — enough to judge the mechanism).
4. For each promising paper extract ONE transferable mechanism — not the whole pipeline. Ask: what
   does it do that our current candidate does not, and does it survive at 575k images with GPS-only
   priors?
5. Post a `finding` via `zs archive post` with the paper name, the mechanism, and a verdict
   (adopt / adapt / reject + why) BEFORE implementing. Later agents build on your review.
6. If you implement, prefer models with pretrained weights already fetched (VGGT, MASt3R/DUSt3R on
   the `zerosearch-weights` volume; check `ls /weights` in the experiment container) over training
   from scratch.

## Code first: find the implementation
Most papers ship code, and the repo often holds the tricks the paper omits (default thresholds, preprocessing, failure notes in issues).
- `zs lit repos "<method or paper name>" [--n 10]` → GitHub repos by stars (name, stars, last push, description).
- `zs lit repo <owner/name>` → README (trimmed) + top-level files. Then `git clone --depth 1` it inside your experiment if worth adapting.
Prefer recently-pushed repos with a license; check `/opt/zs/README.md` in the GPU image first — VGGT, MASt3R, gsplat, COLMAP, GLOMAP are already installed.

## Web + X/Twitter via Perplexity (MCP tools)
You have Perplexity as MCP tools: `mcp__perplexity__perplexity_search` (fast: URLs, facts, recent posts), `mcp__perplexity__perplexity_ask` (short cited answer), `mcp__perplexity__perplexity_context` (read given URLs). Avoid `perplexity_research` (slow, often errors).
- CV researchers post results, tricks and code links on X before papers land: search with a domain filter for x.com / twitter.com, e.g. "pose-free gaussian splatting city scale" restricted to x.com, recency month.
- Use it for what arXiv/GitHub search misses: blog posts, benchmark tables, "X doesn't work for street imagery" reports.
- If a Perplexity call fails with 401/402/quota, run `zs attention "perplexity: <error>" --source perplexity --severity critical --fix "top up / check key"` once, then continue with `zs lit`.
