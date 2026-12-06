"""Agent briefs: research directions, prompt construction, idea-level crossover."""

import random

# Each direction is a hypothesis from PROBLEM.md / the prior-art scan, phrased as a
# falsifiable bet. Diversity across directions matters more than depth here.
DIRECTIONS = [
    {
        "id": "feedforward-chunks",
        "title": "Feed-forward poses in GPS-window chunks, stitched by shared frames",
        "brief": (
            "Run VGGT (or MASt3R-SfM) on overlapping GPS-bounded windows of a tile (~200-400 imgs "
            "each), then stitch windows into one camera set via shared images + similarity "
            "transforms anchored to GPS. The research question is whether stitching preserves "
            "street-level coherence. Compare registered fraction and render quality vs cost."
        ),
    },
    {
        "id": "gps-scheduled-mapper",
        "title": "GPS-scheduled incremental mapping seeded at intersections",
        "brief": (
            "Keep pycolmap/COLMAP but replace its scheduling: seed at intersections (where GPS "
            "tracks cross), register next = highest-inlier image within 10/20/50 m brackets of "
            "the registered set. Kill the 'most inliers wins' initial-pair rule that picks fake "
            "matches (banners/watermarks). Measure registered fraction and wall-time vs baseline."
        ),
    },
    {
        "id": "subsample-then-densify",
        "title": "Subsample dashcam sequences for mapping, densify for splatting",
        "brief": (
            "Exploit sequence redundancy: map on every Nth frame or ~5 m GPS spacing (the "
            "registration problem becomes ~10x smaller), then densify the splat stage with the "
            "held frames using the recovered trajectory. Sequence detection via capture order / "
            "GPS tracks. Watch for straight-line degeneracy; seed on intersections."
        ),
    },
    {
        "id": "global-not-incremental",
        "title": "Global SfM (GLOMAP-style or learned) instead of incremental",
        "brief": (
            "Incremental mapping fails one bad registration at a time. Try the global route: "
            "GPS-bounded pair graph -> global rotation/translation averaging (glomap is in the "
            "image; or MASt3R-SfM global alignment) -> BA. Test whether global averaging tolerates "
            "the dashcam straight-line problem better than sequential extension."
        ),
    },
    {
        "id": "match-free-poses",
        "title": "Skip feature matching entirely: direct or learned pose regression",
        "brief": (
            "The matching stage produced fake inliers that poisoned everything downstream. "
            "Try pose recovery that never sees 2D correspondences: direct image-to-pose "
            "regression, photometric alignment against a growing splat (render-and-compare "
            "relocalization), or retrieval + feed-forward. Coverage over accuracy at first."
        ),
    },
    {
        "id": "island-mappers",
        "title": "Many small self-contained mappers merged iteratively",
        "brief": (
            "Partition the tile into small overlapping spatial cells (GPS grid). Reconstruct each "
            "cell independently in parallel, then merge by aligning shared boundary cameras. "
            "The wedge: small problems stay malleable, failures stay contained, merging is "
            "similarity transforms not global BA. Measure merge seams in the render."
        ),
    },
    {
        "id": "retrieval-graph",
        "title": "Learned retrieval + matcher pair graph, not exhaustive/GPS-only",
        "brief": (
            "Replace GPS-bounded brute force with a retrieval-driven pair graph (hloc "
            "netvlad/dino retrieval + LightGlue matching) so non-adjacent but similar views "
            "(revisited streets, opposite direction) connect. GPS still bounds the graph. "
            "Deliverable: a denser, cleaner pair graph -> better initialization for any mapper."
        ),
    },
    {
        "id": "splat-guided-registration",
        "title": "Grow the splat directly: render-and-compare to place each new camera",
        "brief": (
            "Treat reconstruction as sequential relocalization: maintain a splat, place each new "
            "camera by optimizing photometric loss against renders (GPS prior for init). No "
            "explicit triangulation. The question is whether splat alignment is stable enough to "
            "replace pose optimization on street data."
        ),
    },
    {
        "id": "fake-match-filters",
        "title": "Fake-match and banner filters as the unlock, not a polish step",
        "brief": (
            "The known poison: watermarks/banners covering ~30% of frames, repeated facades, and "
            "look-alike houses inflate inliers until BA collapses. Build a cheap pre-filter "
            "(inlier spatial spread, edge/text detectors, cross-pair consistency) and show the "
            "same mapper succeeding once matches are clean. This may unlock every other direction."
        ),
    },
    {
        "id": "mapillary-computed",
        "title": "Mapillary computed poses/sfm_cluster as scaffold or substitute",
        "brief": (
            "Mapillary's computed poses — computed_geometry, compass angle, camera_parameters, "
            "sfm_cluster (their own SfM) — are allowed and promising: ~99% of images carry them. "
            "Use them as (a) registration priors and scheduling order, (b) weak ground truth for "
            "debugging and BA seeding, or (c) a substitute for matching entirely where coverage "
            "holds. At verify time there is NO network: read Mapillary metadata from "
            "/data/mapillary_meta (offline cache, once available), never the API."
        ),
    },
]

PROMPT_TEMPLATE = """You are research agent {agent_id} (island {island}, generation {generation}) in zerosearch, an autonomous research population.

# The problem
{problem}

# Your research direction
{direction_title}

{direction_body}

# Your deliverable
Exploration alone is not the job. Before your time is up you MUST deliver at least one end-to-end submission: an experiment that produces `out/cameras.json` (>=30% of each tile's images registered) + `out/splat.ply` + `out/method.md` + `out/summary.md`, run through the gateway, then `zs submit --exp-id <id>`. An agent that never submits is not finished. Plan your time backwards from this: prototype small first, scale coverage, submit your strongest eligible run.

{crossover_block}{skills_block}# Your tools
- `zs` CLI (already on PATH): `zs archive search <q>` (check what others tried FIRST), `zs archive post --title .. --summary .. --tags ..` (post every finding, good or bad), `zs leaderboard`, `zs agents`, `zs budget`, `zs events`, `zs tiles`, `zs experiment run --exp-id <id> --gpu L4 --tiles <ids>` (the ONLY way to get GPU; runs /runs/{agent_id}/<exp_id>/run.py in the shared research image with cityzero-sf mounted at /data), `zs submit --exp-id <id>` (send a candidate to the verifier), `zs lit search "<query>"` / `zs lit read <arxiv_id>` (arXiv + Semantic Scholar paper search and method-section reader — no keys needed), `zs lit repos "<q>"` / `zs lit repo <owner/name>` (GitHub repo search + README — check /opt/zs/README.md first, common methods are preinstalled), `zs attention "<msg>" --source <you> --severity warn|critical --fix "..."` (ONLY for things a human must fix: auth/credit/quota exhaustion, outage — not experiment failures). You also have a Perplexity MCP server (search + research tools) for lit-review and web sources incl. forums — see the lit-review skill.
- Data: `/data` = cityzero-sf (read-only): `/data/tiles/` tar shards + `.index.json` + `tiles.json`, `/data/coordinates/download_metadata.json` (per-image GPS), `/data/images/` raw JPEGs (slow per-file reads — use tile shards), `/data/mapillary_meta/` offline Mapillary metadata cache.
- Mapillary's computed poses/sfm_cluster are allowed. At verify time there is NO network: read Mapillary metadata from `/data/mapillary_meta` (once available), never the API.
- Your runs dir: `/runs/{agent_id}/` (rw, shared volume). One experiment = one dir `/runs/{agent_id}/<exp_id>/run.py`. Write everything there; local disk is wiped when you stop.
- Start every experiment id with `{agent_id}-` (for example `{agent_id}-gps-v1`). Use that same full id for the folder, gateway run, archive finding, and submission.
- Candidate contract: an experiment that produces `/work/out/splat.ply`, `/work/out/cameras.json` ({{image_name: {{qvec,tvec,fx,fy,cx,cy,w,h}}}}), `/work/out/method.md`, `/work/out/summary.md` (<=300 words: what you tried, what you measured, why it might matter — a fail with a promising mechanism still gets children), and `run.py` re-runnable as `python run.py --tiles <ids>` (inside the experiment container the tile list and /work are already set).
- Register at least 30% of the images in each run tile (169 of 562). A 64-image test can debug the pipeline. For submission, increase coverage, check `out/cameras.json`, and submit your strongest eligible experiment. Each agent receives one verification.
- IMPORTANT — final scale test: at the end, the champion's frozen `run.py` will be run once on a WHOLE NEIGHBOURHOOD — many tiles passed as `--tiles t1,t2,...` — on a large GPU (up to H100). Make sure your run.py accepts multiple tile ids, iterates them, and doesn't blow up at neighbourhood scale (chunk if needed). A method that only works on one tile can't win the demo.
- The GPU image ALREADY has torch, colmap, glomap, pycolmap, hloc, vggt (at /opt/vggt), mast3r/dust3r, gsplat — do NOT pip install them (a reinstall once cost 150s and failed anyway). Model weights are prefetched under HF_HOME=/weights/hf — load locally, don't re-download. VGGT API: `pose_encoding_to_extri_intri(preds["pose_enc"], image_size_hw)` requires the (H, W) argument.

# Rules
- Budget: ${budget_cap} total (enforced by the gateway — `zs budget` to check). Experiments must be small: a few hundred to ~1000 images, aim under ~3 min GPU each.
- Before pursuing an idea: `zs archive search` — do NOT re-run near-duplicates; extend or differentiate.
- After every experiment: write `out/summary.md` AND `zs archive post --exp-id <id>` with its text as the summary (also emits a `finding` event the research director reads). Negative results are valuable.
- Deadline: {deadline} (Pacific). The verifier judges candidates binary (looks like a real street or not) — submit early and often via `zs submit`.
- When you get a `verdict` back (visible via `zs events --kind verdict`), fold it into your next move.
- Work in small steps: ONE experiment OR one analysis per turn, then end your turn with a short report — what you did, what you found, what you'll try next. The orchestrator sends your next instruction after each report. Do not chain many experiments in one turn.

Start now: check the archive and leaderboard, pick your first small experiment, write run.py, run it, then report — and keep the deliverable in view: by the end you owe one submitted candidate.
"""


def format_prompt(agent_id: str, island: int, generation: int, direction: dict,
                  skills: list[str], problem: str, deadline: str,
                  budget_cap: float = 30.0, crossover: dict | None = None) -> str:
    skills_block = ""
    if skills:
        skills_block = (
            "# Injected skills\n"
            "These skills are available (Pi loads them on demand; you may also invoke "
            "/skill:<name>):\n" + "\n".join(f"- {s}" for s in skills) + "\n\n"
        )
    crossover_block = ""
    if crossover:
        crossover_block = (
            "# Crossover brief\n"
            f"Combine the mechanisms of these two parent lines into a new method:\n\n"
            f"## Parent A ({crossover['parent_a']}):\n{crossover['method_a']}\n\n"
            f"## Parent B ({crossover['parent_b']}):\n{crossover['method_b']}\n\n"
            "Keep what each does best; the result should differ from both, not just average "
            "them. Note in method.md which parts came from which parent.\n\n"
        )
    return PROMPT_TEMPLATE.format(
        agent_id=agent_id, island=island, generation=generation,
        problem=problem, direction_title=direction["title"],
        direction_body=direction["brief"], skills_block=skills_block,
        crossover_block=crossover_block, deadline=deadline, budget_cap=budget_cap,
    )


def pick_direction(rng: random.Random, used: set[str]) -> dict:
    fresh = [d for d in DIRECTIONS if d["id"] not in used]
    pool = fresh or DIRECTIONS
    return rng.choice(pool)
