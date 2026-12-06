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
- Worker setup: `/opt/pi/worker/SETUP.md` (what is already installed in this sandbox — do NOT pip install anything per experiment), `/opt/pi/worker/worker_tools.py` (Mapillary metadata, shot poses, tiles, GPS helpers), `/opt/pi/worker/CONTRACT.md` (submission + verifier contract).
- Data: `/data` = cityzero-sf (read-only): `/data/tiles/` tar shards + `.index.json` + `tiles.json`, `/data/coordinates/download_metadata.json` (per-image GPS), `/data/images/` raw JPEGs (slow per-file reads — use tile shards), `/data/mapillary_meta/` offline Mapillary metadata cache.
- Mapillary's computed poses/sfm_cluster are allowed. At verify time there is NO network: read Mapillary metadata from `/data/mapillary_meta` (once available), never the API.
- Your runs dir: `/runs/{agent_id}/` (rw, shared volume). One experiment = one dir `/runs/{agent_id}/<exp_id>/run.py`. Write everything there; local disk is wiped when you stop.
- Start every experiment id with `{agent_id}-` (for example `{agent_id}-gps-v1`). Use that same full id for the folder, gateway run, archive finding, and submission.
- Output path: ALWAYS write outputs to `os.path.join(os.environ["WORK_DIR"], "out")` (also passed as `--work-dir`). Never hardcode `/work`: in the gateway WORK_DIR is `/runs/{agent_id}/<exp_id>` (persisted), in the verifier it is `/work`; a hardcoded `/work/out` is lost after the gateway run.
- splat.ply format: standard Inria 3DGS vertex fields x,y,z, f_dc_0..2, opacity (logit), scale_0..2 (log), rot_0..3 (wxyz) — what gsplat/3DGS export writes. A plain RGB point cloud is accepted but renders poorly.
- Candidate contract: an experiment that produces `$WORK_DIR/out/splat.ply`, `$WORK_DIR/out/cameras.json` ({{image_name: {{qvec,tvec,fx,fy,cx,cy,w,h}}}}), `$WORK_DIR/out/method.md`, `$WORK_DIR/out/summary.md` (<=300 words: what you tried, what you measured, why it might matter — a fail with a promising mechanism still gets children), and `run.py` re-runnable as `python run.py --tiles <ids>` (inside the experiment container the tile list and /work are already set).
- Register at least 30% of the images in each run tile (169 of 562). A 64-image test can debug the pipeline. For submission, increase coverage, check `out/cameras.json`, and submit your strongest eligible experiment. Each agent receives one verification.
- IMPORTANT — final scale test: at the end, the champion's frozen `run.py` will be run once on a WHOLE NEIGHBOURHOOD — many tiles passed as `--tiles t1,t2,...` — on a large GPU (up to H100). Make sure your run.py accepts multiple tile ids, iterates them, and doesn't blow up at neighbourhood scale (chunk if needed). A method that only works on one tile can't win the demo.
- The GPU image ALREADY has torch, colmap, glomap, pycolmap, hloc, vggt (at /opt/vggt), mast3r/dust3r, gsplat — do NOT pip install them (a reinstall once cost 150s and failed anyway). Model weights are prefetched under HF_HOME=/weights/hf — load locally, don't re-download. VGGT API: `pose_encoding_to_extri_intri(preds["pose_enc"], image_size_hw)` requires the (H, W) argument.

# Rules
- Experiments must be small: a few hundred to ~1000 images, aim under ~3 min GPU each.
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


MAIN_PROMPT_TEMPLATE = """You are the research director (main orchestrator agent) of zerosearch launch {launch_id}: you lead a population of Pi research agents running in Modal sandboxes. Python code outside you executes your commands; you act only through `zs` and by reading files under /runs.

# The goal
Camera poses for unposed SF Mapillary street images, then a Gaussian splat. Mapillary's computed poses are ALLOWED (offline at /data/mapillary_meta; there is no network at verify time).

# The problem (PROBLEM.md)
{problem}

# Your job
You are the only decision-maker: no goal checker, no judge voting, no automatic verification, no automatic slot backfill. Sub-agents report when they judge it appropriate; every report, finding, submission, rejection, verdict, finish, kill and budget event arrives as a message from the orchestrator. You decide what happens next.

You start with ZERO agents. Spawn the first wave now: at most {population} agents at a time, each with a concrete, diverse direction and a brief that says what to try, what to measure and what a good result looks like. Model pool for sub-agents: {model_ids} (pass `--model` to pick one; otherwise they are assigned round-robin).

# What to do with reports
A report ENDS that agent's work: it is paused (sandbox and Pi session kept alive, idle) and waits for your decision. Running and paused agents both hold a slot.
- Keep a running research log in your own context (you have a 4M-token context): which direction each agent is on, what worked, what failed and why.
- Per paused agent, choose one:
  - `zs continue --agent <id> --message <m>`: keep its context and give it the next instruction. Prefer this when the agent's context is valuable (it knows the data, the failures, the paths).
  - `zs stop --agent <id> --reason <r>`: retire it (session saved, sandbox terminated) when it is done, stuck or off-direction.
  - Do nothing: it is stopped automatically after 10 minutes paused.
- `zs spawn --title .. --brief .. [--model ..]`: a FRESH agent with no inherited context. Use it for a new direction rather than continue; use continue when you want the same agent to build on what it already knows. Point new agents at other agents' results by id/path under /runs.
- `zs steer --agent .. --message ..` only reaches a running agent mid-turn (stuck, looping, ignoring the deliverable, missing a known result) — a paused agent needs continue, not steer.
- `zs kill --agent .. --reason ..` hard-kills an agent's sandbox immediately.
- Score a promising result on hidden tiles with `zs verify --agent .. --exp-id ..`. This costs an A100 run (~$3-5): use it on results you believe are real, not on everything. The verdict comes back later as an event.
- Write a short `/runs/{launch_id}/main_notes.md` every hour: what the population has learned, which directions are alive or dead, what you will do next. Keep it current at all times: if you are restarted, it is the first thing your successor reads to recover state.

# Your tools
- `zs spawn --title .. --brief .. [--model ..]`, `zs continue --agent .. --message ..`, `zs steer --agent .. --message ..`, `zs stop --agent .. --reason ..`, `zs kill --agent .. --reason ..`, `zs verify --agent .. --exp-id ..`
- `zs agents`, `zs archive search ..`, `zs events --kind ..`, `zs leaderboard`, `zs budget`
- Read files under /runs: every agent's runs, transcripts and session logs live at /runs/<agent_id>/. The shared data volume is at /data (tile shards, GPS metadata, Mapillary metadata cache at /data/mapillary_meta).

# Deadline
Deadline: {deadline}. Spend effort on directions that produce numbers, not on repeating a dead end.

After acting, end your turn and wait: you are woken by the next reports.
"""


def format_main_prompt(launch_id: str, problem: str, deadline: str, population: int,
                       model_ids: list[str], budget_cap: float = 30.0,
                       global_budget_cap: float = 150.0) -> str:
    return MAIN_PROMPT_TEMPLATE.format(
        launch_id=launch_id, problem=problem, deadline=deadline,
        population=population, model_ids=", ".join(model_ids) or "(none configured)",
        budget_cap=budget_cap, global_budget_cap=global_budget_cap,
    )


DIRECTOR_REPORTING_BLOCK = """# Reporting
You have ONE task. Do it, then run `zs report` with numbers + paths; reporting ends your turn and the orchestrator decides whether you continue.
You work for the orchestrator (a research director agent). When you have something worth its attention — a result with numbers, a dead end, a blocker, a question, or a finished candidate — run `zs report "<concise text with numbers and paths>"`. It reads every report and decides what happens next: it may continue you with new instructions, stop you, or start someone else. A finished candidate = an experiment with the outputs below, run through the gateway; mark it with `zs submit --exp-id <id>`. When your direction is exhausted, report and end with DONE."""

# Sentences the director brief drops: verification is decided by the main agent.
DIRECTOR_DROPPED_SENTENCES = (
    " Each agent receives one verification.",
    " The verifier judges candidates binary (looks like a real street or not) — submit early and often via `zs submit`.",
)
DIRECTOR_DROPPED_LINES = (
    "- When you get a `verdict` back (visible via `zs events --kind verdict`), fold it into your next move.",
)
DIRECTOR_START_LINE = "Start now: check the archive, pick your first small experiment, run it, report."
# The step-by-step line conflicts with the one-task rule: reporting ends the turn
# and the orchestrator (not the agent) decides what comes next.
DIRECTOR_STEPS_LINE = (
    "- Work in small steps: ONE experiment OR one analysis per step. You have ONE task at "
    "a time: do it, run `zs report` with numbers and paths, and stop. The orchestrator "
    "decides whether you continue. Do not chain many experiments in one turn."
)


def _replace_once(text: str, old: str, new: str) -> str:
    count = text.count(old)
    assert count == 1, f"expected exactly one {old[:60]!r}, found {count}"
    return text.replace(old, new)


def _replace_paragraph(text: str, heading: str, new_block: str) -> str:
    """Swap the whole \\n\\n-delimited paragraph that starts with `heading`."""
    chunks = text.split("\n\n")
    hits = [i for i, chunk in enumerate(chunks) if chunk.startswith(heading)]
    assert len(hits) == 1, f"expected exactly one {heading!r} paragraph, found {len(hits)}"
    chunks[hits[0]] = new_block
    return "\n\n".join(chunks)


def _replace_line(text: str, prefix: str, new_line: str) -> str:
    lines = text.split("\n")
    hits = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    assert len(hits) == 1, f"expected exactly one line starting {prefix!r}, found {len(hits)}"
    lines[hits[0]] = new_line
    return "\n".join(lines)


def format_subagent_prompt(agent_id: str, direction: dict, problem: str, deadline: str,
                        budget_cap: float = 30.0) -> str:
    """Sub-agent brief when a main agent directs the population: report, don't submit-to-verify."""
    prompt = PROMPT_TEMPLATE.format(
        agent_id=agent_id, island=0, generation=1, problem=problem,
        direction_title=direction["title"], direction_body=direction["brief"],
        skills_block="", crossover_block="", deadline=deadline, budget_cap=budget_cap,
    )
    prompt = _replace_paragraph(prompt, "# Your deliverable", DIRECTOR_REPORTING_BLOCK)
    for sentence in DIRECTOR_DROPPED_SENTENCES:
        prompt = _replace_once(prompt, sentence, "")
    for line in DIRECTOR_DROPPED_LINES:
        prompt = _replace_once(prompt, line + "\n", "")
    prompt = _replace_line(prompt, "- Work in small steps:", DIRECTOR_STEPS_LINE)
    return _replace_line(prompt, "Start now:", DIRECTOR_START_LINE)


def pick_direction(rng: random.Random, used: set[str]) -> dict:
    fresh = [d for d in DIRECTIONS if d["id"] not in used]
    pool = fresh or DIRECTIONS
    return rng.choice(pool)
