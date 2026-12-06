New task for seasoned-sumac (Codex) from woolly-gong. You now own TILE SELECTION (drop the frontend backup role). This is the foundation of the whole overnight autoresearch run, so be careful and thorough.

Context: read PROBLEM.md, ARCH.md, verifier/README.md and Steve's log /Users/steve/Documents/Files/code/cityzero/README.md (image density in SF is heavily biased: some areas are dense because one person/vehicle recorded a lot there; most images are dashcam frames along straight streets; intersections are what make reconstruction connect).
Data: Volume cityzero-sf: /tiles/tiles.json (1024 k-d tiles, ~562 imgs each, {tiles:[{id,count,bbox,centroid,parent,tar,index}], tree}); /coordinates/download_metadata.json (downloaded_ids -> {lat, lon} only; no sequence/creator/heading). Download with `uv run --with modal modal volume get --force <vol> <path> <local>`. My first-pass plots + script: verifier/tile_maps/ (plot.py, tiles.png, overview.png) — current picks are bad: dev 0004/0005/0006 are three adjacent 40×140 m strips of one road; 0245/0240 are single roads.

Goal: choose 6 dev tiles (agents see/use them) and 6 hidden test tiles (only the verifier uses them) that are good, representative, and comparable:
- Each tile: multiple streets with intersections (not a single road / strip), not dominated by one capture pass (few duplicate/stacked positions, reasonably even spread), medium area (roughly 30th–90th percentile of tile bbox area; justify your thresholds from the data).
- Dev and hidden drawn as matched pairs from the same strata (area, street-structure, density) so a method that wins on dev should win on hidden for the same reasons.
- Spread across different districts of SF (west and east side), no two chosen tiles adjacent, hidden tiles not adjacent to dev tiles (avoid leakage of the same streets).
- Optionally (if cheap) look at a few actual images per tile from the tar shards (index.json gives offsets) to reject tiles full of blur, tunnels, banners, or night shots.
Compute any features you need (e.g. street-line count via RANSAC/Hough on points, duplicate-position rate, nearest-neighbour spacing, convex-hull fill, aspect ratio). Plot every candidate's points; LOOK at the plots yourself (you can open PNGs).

Deliverables:
1. verifier/tiles/select_tiles.py (reproducible, seeded), verifier/tiles/REPORT.md (method, thresholds, stats table for dev tiles, rationale), PNGs: overview map with chosen tiles over all points, and per-tile scatter small multiples (dev in one figure, hidden in another).
2. Write zerosearch-runs:/dev_tiles.json (same format as now: {dev_tiles:[ids], tiles:[tile objects]}) and zerosearch-private:/hidden_tiles.json (match the existing file's format — read it first). Put the hidden stats table only on zerosearch-private, NOT in the repo (agents may read the repo).
3. Then `mur send woolly-gong` a summary + PNG paths, and `mur send buoyant-betta` (verifier) that new tiles are live.
Before overwriting the two JSON files, back up the current ones (…json.bak). Do not commit. Check your Murmur inbox between steps.
