# WORKING.md

Append-only working log for zerosearch. Never edit or delete past entries; add a new timestamped entry to correct one. Format: `## YYYY-MM-DD HH:MM PST — topic`.

---

## 2026-12-05 15:46 PST — Project goal and context (backfill of today's session)

**Event:** MomenTUM Hackathon (TUM.ai), Antler HQ, 144 Townsend St, SF. Hacking ends Sun Dec 6 13:00 (submission ~12:30). Pitches after, prizes 16:00.

**Track:** Modal "autoresearch": use Modal's Model APIs (+ Modal generally) to automate research. Judged on coolest result AND how clearly Modal helped automate the research. Prizes $1k + $5k credits / $500 + $3k / $250 + $2k. We have $250 Modal credits.

**Goal:** a fully Modal-powered autoresearch system that finds an order-of-magnitude improvement for city-scale reconstruction (camera poses from unposed images → Gaussian Splats), beyond COLMAP/GLOMAP/Rome-in-a-Day. Demo target: a great-looking splat of one SF neighborhood (e.g. North Beach, Chinatown) via a core algorithmic improvement; stretch: all of SF. Benchmark ladder: neighborhood → district → city. We want magnitudinal improvements, not marginal; agents run small, targeted experiments that look for wedges that scale.

**Core problem:** many images (575,450), no camera poses. Need poses, then scalable splats. Full COLMAP baselines are too slow to run; old COLMAP match DBs not transferred (not fruitful, unlikely to give a 10× wedge).

## 2026-12-05 15:46 PST — Architecture decisions so far

- **Inspiration: ARTEX** (agent harness; offensive pentest tool, so borrow architecture only, never install/run it). Borrowed ideas: planner wakes on graph change and dispatches 0..N intents; workers claim one intent, execute, write back, stop; dual graph (shared "asset" graph = city tiles/image groups/models; per-task exploration graph = goal→intent→fact/finding lineage); workers search each other's traces; shared todolist for ordered chains; retester ≈ our verifier.
- **Search philosophy (Steve's notes):** random exploration + greedy heuristics; never re-search, only extend; novelty (if p>0 worth trying); contrarians / 9th man; vote like XGBoost; parallelism; avoid local minima; bidirectional free (novelty) vs constrained (hard goals) exploration; environment includes internet + academia. "What makes good search": pursuit of novelty, orthogonal exploration, diversity, change in perspective.
- **Mechanisms:** skills injected at random into agents' system prompts as mutation (e.g. orthogonal-ideas, retrospective-research, lit-review, contrarian, scale-test); free vs constrained agents done via skill injection, not separate agent types. Novelty archive (hub rejects near-duplicate experiments). GA/optimization ideas under consideration: successive halving/Hyperband (= the benchmark ladder), MAP-Elites, island model, idea-level crossover, fitness sharing, adaptive mutation on stagnation, explore→exploit annealing toward the deadline.
- **Verifier is code, never an LLM.** Promotion decision is binary (promote/kill vs parent on fixed tiles). Metric still OPEN (see below).
- **Goal-checking:** copy Claude Code `/goal` design (after each turn, a small model returns met / not met / impossible + reason; not-met reason fed back) as a Pi extension, plus a code watchdog that nudges stalled agents (e.g. job log silent 5 min). Reporting is ARTEX-style: agents report when they find something interesting, not on a fixed heartbeat.
- **Feedback rule:** extremely tight loops. Check the derivative of anything long-running within 5 min. No experiment runs unsupervised.
- **Budget:** $30 cap per sub-agent, stated in its prompt, enforced by a GPU gateway (all GPU requests go through it; it logs + budgets).
- **Components:** (1) Data: Modal Volume v2. (2) Compute: Modal GPU functions via gateway. (3) Agent VMs: Modal CPU Sandboxes running Pi. (4) Hub: Modal web service, single writer of the event log; orchestrator lives on Modal. (5) Timeline front-end (ARTEX-like, scrollable: agents running, GPUs each, lineage over time).
- **Models:** fast DeepSeek for research agents; a smarter model (Kimi K3.1 Pro / Qwen3.8-Max) for the orchestrator.
- **External sources:** arXiv API + Perplexity (API key as Modal Secret); X/Twitter coverage via Perplexity unverified, X API fallback.
- **Presentation:** architecture drawn in Excalidraw (also the pitch deck).

## 2026-12-05 15:46 PST — Open questions

1. Fitness metric (most important; must work at 200 images and at 575k). Proposal: % images whose recovered pose is within X m of GPS after similarity alignment (X≈10–15 m), correctly-posed images per GPU-$, held-out-view PSNR for splats on tiles that pass. Binary promotion vs parent on fixed tiles. Awaiting Steve.
2. Hidden held-out tiles for promotion, so agents don't overfit dev tiles.
3. Unit of evolution: hypothesis + code patch + config, stored on Volume; crossover at idea level.
4. Base image toolkit: COLMAP, GLOMAP, gsplat, hloc, VGGT, MASt3R preinstalled.
5. Overnight budget/schedule: concurrency, agent lifetime, reserve ~3 h + ~$40 for final production run + viewer by 12:30.
6. Sandbox policy: internet on, no Azure/GitHub creds inside, kill switch.
7. Timeline event schema, e.g. `{t, agent_id, parent_id, kind, gpu_type, gpu_count, cost, payload}`.

## 2026-12-05 15:46 PST — Azure (source data)

- `az` CLI logged in. Storage account `cityzerobackup`, RG `cityzero`, share `cityzeroshare`, ~807.7 GiB total.
- Contents: `images/` 575,451 files (161.8 GiB), `images_tar/` duplicate tar (162.2 GiB), `ft_match_db/database.db` 421.4 GiB, `mapper_db/` 43.8 GiB, `mapper_tar/` 10.9 GiB, `snapshots/`, `image_boxes/`, `coordinates/`, `colmap_db_schemas/`.
- Backblaze `b2:cityzero-sf-backup` is dead (rclone key doesn't resolve). Azure is the live archive.
- Read-only SAS stored in Modal Secret `cityzero-azure`, expires 2026-12-07T23:28Z.
- Egress: Steve accepts Azure egress costs. Transfer incurred ~37 GB redundant egress from resume passes re-copying present files (cause unknown).

## 2026-12-05 15:46 PST — Modal Volume `cityzero-sf` (transfer DONE, verified)

- Volume v2 `cityzero-sf`. Matches Azure manifest exactly: 0 missing / wrong-size / extra.
- `images/`: 575,450 JPGs + .gitkeep, 173,702,846,514 B. Path `/images/<md5(filename)[:2]>/<filename>`, 256 dirs, 2,124–2,408 files each (v2 limit is 262,144 files/dir).
- `image_boxes/` 21 files / 8.05 GB; `snapshots/` 6 / 76.7 MB; `coordinates/` 1 / 54.2 MB (likely per-image GPS — to inspect, needed for the metric); `colmap_db_schemas/` 11 / 5 KB; `/sf_geodata/` 2 files (from local cityzero/data/sf_geodata); `/_transfer/manifest.tsv.gz`.
- NOT transferred: `ft_match_db`, `mapper_db`, `mapper_tar`, `images_tar`.
- Throughput: 20×500 test ~1,250 files/s, 390 MB/s steady. Full run 150 containers × 32 threads: 5.6 min, avg 1,717 files/s, 541 MB/s. 6 transient HTTP 500/503 errors, fixed on resume. Storage throughput is not a bottleneck.
- Code: `transfer/` (deployed app `cityzero-transfer`, now stopped, 0 containers). Status: `uv run --with modal python transfer/run.py status full`.
- Rule: shut down containers as soon as a job finishes.

## 2026-12-05 15:46 PST — Modal facts (from docs + CLI)

- CLI 1.7.0 at `~/.local/bin/modal`, profile `stiven-martinez`, workspace `stiven-martinez`. Python lib in `~/.venvs/global`.
- Volumes v2: hundreds of concurrent writers to distinct files, unlimited files, ≤262,144 per directory; same-file concurrent writes are last-write-wins. Create with `version=2`.
- Sandboxes: default 5 min lifetime, `timeout` up to 24 h (snapshots to go longer). GPU sandboxes need `runtime="gvisor"` and are preemptible.
- Model APIs: Shared Endpoints (per-token, no idle cost, OpenAI/Anthropic-compatible, via `us-west`) and Dedicated Endpoints. Shared models + $/Mtok in/out: GLM 5.3 Flash NVFP4 0.15/0.50; DeepSeek V4.1 Flash 1017 0.25/1.00; DeepSeek V4.1 Flash 0.30/1.20; GLM 5.3 Flash 0.45/1.50; Muse Spark Open 1.25/4.25; GLM 5.3 1.40/4.40; Inkling NVFP4 1.20/5.00; Qwen3.8-Max (and VL) 2.00/6.00; Kimi K3.1 Pro 2.00/10.00; Kimi K3 3.00/15.00. Dedicated Endpoints can serve other supported models / custom weights.
- Docs say plan credits cannot pay for Shared Endpoint usage. Observed so far: billed $0, credits line equals metered to the cent, but token spend ($0.0035) too small to prove credits cover it. Steve is watching the balance; fine if out of pocket.
- Billing: `modal billing summary --json` (month), `modal billing report`, `modal billing rates`. CLI cannot show remaining credit balance (dashboard Usage & Billing). Spend limits configurable there.
- As of ~23:42Z: metered ~$4.49–5.43 total, billed $0.

## 2026-12-05 15:46 PST — Pi in Modal Sandbox (DONE, 10/10 pass)

- Harness choice: Pi (local 1.8.0, `~/.pi/agent`), has background-jobs extension (wake on exit), skills, models.json custom providers, extension API.
- Endpoint `zerosearch-ds41-flash` (DeepSeek V4.1 Flash 1017 Shared Endpoint), hostname `stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct`, proxy token in Modal Secret `pi-modal-proxy-token`. Left live.
- Passing: image + pi 1.8.0, one-shot print on Modal endpoint, background-job wake **only via RPC driver** (`sandbox/rpc_agent.py`; `pi -p` does not wake), skill discovery, model's bash reads a Volume, launch.py (skill upload + rw volume), exit 1 on bad credential, exit 2 on deadline.
- Recipe: `cd sandbox && uv run launch.py --model-id stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct --prompt "..." --volume cityzero-sf:/data --volume <results>:/results:rw --skills <dir>` (see `sandbox/README.md`). Mounting `cityzero-sf` itself in a Pi sandbox untested.
- Caveats: agent can read the proxy token (budget must be enforced by our gateway); network open; **launch.py must stay connected**, so the orchestrator must run on Modal, not the laptop.
- Cost: ~$0.0035 LLM + ~$0.006 sandbox; billed $0.

## 2026-12-05 15:46 PST — Tooling and coordination

- Repo: private GitHub `SomeoneElseSt/zerosearch`. Murmur initialized (section in AGENTS.md/CLAUDE.md, refs `refs/murmur/team`, `refs/murmur/names`) and joined. `mur ui` shows agents; `mur join --leave` undoes.
- Agents (Murmur names): `strong-towel` = coordinator (this Claude Code session, Opus). `logical-anvil` = transfer (Sonnet, done). `vermilion-carousel` = Pi-sandbox (Sonnet, done). GPU-infra agent (Sonnet, running): GPU cold starts + $/hr, volume read/decode throughput on GPU, 8-way fan-out, Sandbox→GPU function call, events to `modal.Dict` `zerosearch-events`; cap ~$5. Agents run in Rex panes beside Steve's.
- Devin MCP added (service user `cog_` key, user scope); GitHub integration installed in Devin org. Candidate Devin jobs: timeline front-end, hub service.
- Chalk CLI/SDK set up (team `zerosearch`) but not needed; Modal Sandboxes cover agent VMs.

## 2026-12-05 15:58 PST — Cleanup + ground-truth findings

- Deleted Modal Secret `cityzero-azure` (Azure SAS) at Steve's request; no SAS found in `transfer/` code. The SAS itself stays valid until 2026-12-07T23:28Z unless the storage account key is rotated (not done).
- Closed the finished transfer and Pi-sandbox agent panes. No Modal containers running. Endpoint `zerosearch-ds41-flash` + Secret `pi-modal-proxy-token` kept (needed).
- **GPU blocker:** `modal deploy` of GPU functions fails: "Please add a payment method to use L4 GPU functions." Steve must add a card in Modal Settings → Billing (and set a spend limit). GPU agent `cruising-quail` continues non-GPU checks meanwhile.
- **Ground truth in our data:** `coordinates/download_metadata.json` = `{total_found: 575753, total_downloaded: 575450, downloaded_ids: {id: {lat, lon}}}` for all 575,450 images; lat/lon only (no heading, altitude, timestamp, camera params). Lat range 37.7034–37.8324. `sf_geodata/sf_image_ids_coords.json` is the same structure; `sf_image_ids.json` lists ids only. The downloader (`cityzero/wip/scripts/get_gps_coords.py`) requested Mapillary field `geometry` = original GPS, NOT `computed_geometry`. Decimal precision varies (76% have 12 decimals).
- Images have NO EXIF at all (sample 470119105202779.jpg: 1920×1080, empty EXIF/GPS).
- `image_boxes/`: `all_images.txt` + quadrant dirs `ne nw se sw fringes` (spatial partition from cityzero segmentation). `snapshots/0`.
- Opportunity: Mapillary Graph API offers `computed_geometry`, `computed_compass_angle`, `computed_rotation`, `camera_parameters`, `camera_type`, `sfm_cluster` per image (Mapillary's own SfM). Would give much stronger pose ground truth + intrinsics. Needs a Mapillary token.

## 2026-12-05 16:01 PST — GPU payment gate bypass found (do NOT use)

- GPU agent `cruising-quail` found that `Function.with_options(gpu=...)` on a CPU-deployed function runs GPUs (L4, T4, L40S, A100-80GB, H100 each ran a few-second container, est. a few cents) despite the "add a payment method" gate on deploys. It stopped immediately; gateway locked to CPU. Decision: never build on this path. Steve to add a card; GPU tests rerun after (~10 min). Optionally report the gap to Modal.

## 2026-12-05 16:12 PST — Diagram, Devin, prebuilt image

- Architecture diagram lives on the Excalidraw MCP canvas at http://localhost:3000 (5 layers, AWS-style icons: cylinder = storage, λ = Modal Function, >_ = Sandbox, chip = GPU Function, LLM = Model API). Verifier metric box still TBD.
- Metric discussion: Steve rejects GPS-based fitness (hackable: agent can arrange known-neighborhood images to lower loss) and wants beauty-driven. Proposal pending his OK: main score = held-out real-photo reconstruction quality (LPIPS/SSIM/PSNR on ~10% hidden views, verifier-only) × coverage (share of tile images used); secondary = pairwise A/B vision-model judgments on fixed flythrough renders → Elo; demo shows the metric curve over time. Agreed: hidden test tiles for promotion; individual = hypothesis + code patch + settings, crossover at idea level; event schema `{t, agent_id, parent_id, kind, gpu_type, gpu_count, cost, payload}`; sandbox policy internet on, no Azure/GitHub creds, kill switch.
- Murmur names: coordinator is now `woolly-gong` (was `strong-towel`). Devin CLI = `rapid-skink` (SWE-2 High, bypass mode). Devin has Murmur MCP (`devin mcp add -s user murmur -- mur mcp`) but does NOT wake on messages: send via Murmur, then nudge its pane with `rex send` + Enter (Enter sometimes needs sending twice).
- Devin assigned: build the shared prebuilt Modal image in `image/` (CUDA devel base, torch, gsplat, COLMAP, GLOMAP, pycolmap, hloc, VGGT, MASt3R + weights, generic libs PIL/OpenCV/etc., node for Pi). Smoke test on CPU; no GPU tests until Steve adds a card; no payment-gate bypass.
- Steve prefers Rex split panes, not tabs, for agents.

## 2026-12-05 16:20 PST — GPU results + Volume cold-read bottleneck

- GPUs work (card added). Cold start to first line / $/hr: L4 2.7 s $0.74; L40S 2.9–3.5 s $1.99; A100-80GB 2.2–3.2 s (once 6.7) $2.69; H100 2.2–2.9 s $4.29. Capacity available immediately (single containers). Sandbox→GPU via gateway + proxy token works (tested CPU).
- **Bottleneck:** cold reads of small files from Volume `cityzero-sf` cap at ~5–6 files/s (~1.8 MB/s) PER CONTAINER, in us-east and eu-west, regardless of 1/16/64/256 threads or spreading across 64 shard dirs (so not per-directory, not mainly region). Warm re-reads ~1,800 files/s. A single 54 MB file reads at 53–97 MB/s. → Small-file layout is the problem.
- Decode: CPU 560 img/s with 16 threads (2.2 MP images); GPU nvjpeg on L4 only 65/s → decode on CPU.
- Plan (pending numbers): repack images into large per-GPS-tile shard files (~200–500 MB) on the Volume with a many-container job; GPU agent measuring big-file parallel reads + repack time first.
- Diagram redone left→right (Volume → orchestrator/hub → agents → GPU gateway → GPU experiments → verifier → back to hub), Azure removed, legend added.

## 2026-12-05 16:30 PST — Prior art scan (pplx): what to borrow

- Landscape: Karpathy autoresearch (single agent, edit→fixed-budget run→keep if better); FunSearch/AlphaEvolve/OpenEvolve/ShinkaEvolve/CodeEvolve (program DB + islands + evaluator); AI Scientist v1/v2; EurekAgent; Anthropic Automated W2S Researcher (AAR); Heuresis (search strategies + QD); Little Scientist (Kuhn agent at plateaus); Organon/AIDE² (evolve the harness itself).
- Borrow:
  1. Assign DIVERSE directions per parallel agent (AAR: directed >> undirected hill-climbing). = our skill injection.
  2. Less imposed workflow; fixed propose→plan→smoke→full loops underperformed "no workflow" (AAR). Give goal + tools + budget, not a script.
  3. Reward hacking is common (30% on open-ended research tasks; 57% BaitBench; prompting "don't cheat" cuts only ~6 pts). Defenses: metric computed outside agent control, hidden test views never mounted in sandboxes, verifier re-runs the agent's pipeline from its submitted code (independent recomputation), host-side check the GPU job actually ran, return terse verdicts (detailed rejection reasons double evasion).
  4. Fixed time/compute budget per experiment so results are comparable (Karpathy).
  5. Paradigm-shift injector at plateaus (Little Scientist "Kuhn agent") = our contrarian/9th-man skill triggered by the watchdog when the metric stalls.
  6. Artifact engineering: shared progress memory of solutions/logs/eval results (EurekAgent) = hub + novelty archive; agents read each other's traces (ARTEX).
  7. Single-incumbent loops collapse into local tweaks (Organon) → keep a population/islands, not one best.
  8. Agents tweak minor params forever when the task is open-ended (BaitBench) → novelty archive + reject near-duplicates.

## 2026-12-05 16:45 PST — Modal GPU limit

- Workspace stiven-martinez has a **10 concurrent GPU limit** (plan cap; warning emails received). At the time of checking, 0 containers were running.
- Rule: each test agent ≤4 GPUs at once, `max_containers` set on every GPU function, CPU-only containers for I/O tests. The overnight orchestrator must enforce a global GPU semaphore ≤10 (likely ~8 to leave headroom) in the GPU gateway.

## 2026-12-05 16:50 PST — GPU agent handed off

- cruising-quail stopped; handoff at /tmp/zerosearch-gpu-handoff.md (durable copy gpu/HANDOFF.md). No containers left, its apps/token/scratch volume deleted.
- GPU-limit emails were its 14-job fan-out (peak 10 GPUs).
- **Volume fix lead:** the ~6 cold files/s cap is per PROCESS, not per container. 128 processes → 410 files/s; 8 containers × 64 processes → 2,270 files/s. Try multiprocess reads before repacking (repack est. 5–10 min, <$1, not started).
- Not verified yet: Sandbox → real GPU call; GPU inside a Sandbox. Devin (resume pane) continues.

## 2026-12-05 16:15 PST — Chalk benchmarks (vs Modal)

- Full report: `chalk/RESULTS.md`. Scripts: `chalk/exp*.py` (not committed).
- **Small files SOLVED:** Chalk Volume (9p mount) cold-read 2,000×300KB at 2,071 f/s single-thread, 3,632 f/s @16 thr (0.6–1.1 GB/s) from a fresh sandbox — vs Modal's 5–6 f/s cap. Writes 3,108 f/s. Big file: 904 MB/s read, ~160–260 MB/s write. No shard-packing needed (tested 600 MB scale only).
- Sandbox start 0.8–1.5 s; lifetime accepted 24 h and 7 d values; internet egress 311 MB/s (Hetzner); gVisor HOST sandboxes; disk / 25G /tmp 126G.
- **GPU: none.** nvidia-l4/t4/l40s all return "serverless GPU capacity is unavailable" (repeated). Modal stays the GPU plane.
- **Concurrency cap: 16 vCPU env quota** (~16–32 small sandboxes); raise via dashboard Settings > Quotas.
- Caveats: mounted-volume writes need sync+settle before writer terminates (lost one 500 MB file otherwise); SDK read_file sees only committed versions while mounts see live FS; min mem = 2 Gi/vCPU.
- Cleanup verified: 0 non-terminated sandboxes, bench volume deleted. Spend: only CPU sandbox-seconds, well under $15.
- Recommendation: Chalk for agent VMs + shared volume; Modal for GPU jobs. Ask Chalk about GPU + quota.

## 2026-12-05 17:00 PST — Chalk benchmark (lovable-cradle / Devin)

- chalk/RESULTS.md. Small-file cold reads 2,071 f/s single-thread, 3,632 f/s @16 threads (~1.1 GB/s) vs Modal 5–6 f/s/process; big file 904 MB/s; writes 3,108 f/s. Tested at 600 MB only.
- Sandbox start 0.8–1.5 s, lifetime up to 24 h/7 d, egress 311 MB/s.
- **No GPU capacity** in our Chalk env (L4/T4/L40S unavailable). 16 vCPU quota (~28 half-core sandboxes). Volume writes need sync + ~3 s settle before terminating the writer, else data loss.
- All terminated, ~$0.
- Take (pending user): images must sit next to the GPUs, which are Modal-only, and Modal multiprocess reads reach ~2,270 f/s. So Chalk's I/O advantage doesn't help the GPU path. Chalk is an optional home for agent sandboxes only.

## 2026-12-05 16:20 PST — Volume small-file fix: shard repack vs mirror, MEASURED (wild-desert)

Resumed GPU-infra work from `/tmp/zerosearch-gpu-handoff.md` (cruising-quail's; his key late finding:
threads don't scale ~6 files/s but PROCESSES do — 64-128 proc → 265-410 files/s/container, 8×64 = 2,270 agg).
Ran `gpu/pack_diag.py` (ephemeral CPU app `zerosearch-pack-diag`, us-east, 8CPU/8GiB, 4 shards × 1000 imgs ≈ 300MB):

| strategy | files/s per container | MB/s |
|---|---|---|
| naive mirror: mount → /tmp, 64 proc readers | 183 | 55 |
| mirror via SDK `read_file`, 64 threads | 108 | 32 |
| **pack**: proc reads → tar+index → volume write | read 207–322, write ~0.5s, commit ~1.7s | ~300 write |
| **shard stream** (one 300MB file, cold) | — | 141–384 |
| **shard member pread** (16 proc, index offsets) | 973–1070 | 287–322 |
| shard `tar -xf` → /tmp | 1334–1982 | 410–599 (cache-assisted) |
| same shard × 4 containers | — | 173, then 933–1865 |

**Verdict: repack into per-GPS-tile shards wins.** Whole-tile stage ≈ 1.4–2.7 s vs ~4–5.5 s naive mirror;
more importantly member-level pread gives ~1000 files/s COLD random access with zero staging — a read-through
cache for free (no per-file ops at all). Same-file concurrent readers appear to get server-side cache assist
(0.9–1.9 GB/s after first reader — staggered starts, treat as likely-warm, unverified for synced-cold).
SDK path never wins. CloudBucketMount/etc. unjustified (needs bucket + 174 GB re-upload); skip.

**Repack cost estimate** (still NOT run): read-bound ~200–320 files/s/container ⇒ 12 CPU containers ≈
2.4–3.8k files/s ⇒ 575k files in ~3–4 min + trivial writes; est. wall 5–10 min, <$1. Caveats: rate could
sag at 12–16 concurrent (driver should watch live rate); untar/ranged numbers partly warm (post-reload()).
GPU-container mount reads untested (identical path; DataLoader workers are processes → expect same).
Test shards + indexes live on scratch volume `zerosearch-gpu-probe-scratch` under `pack-diag/` (~1.2 GB).

Proposed repack: ~600 equal-count GPS tiles (~1000 imgs, ~300MB) via lat-band→lon sort of
`sf_image_ids_coords.json`; format `/tiles/tile-<id>.tar` + `.index.json` ({name:[offset,size]}) on
`cityzero-sf`; `tiles.json` manifest. Awaiting woolly-gong go-ahead before the full run.

## 2026-12-05 17:30 PST — Problem statement, contracts, builders launched

- Read cityzero/README.md; distilled into PROBLEM.md (data, what failed and why, hypotheses, what "good" means, constraints). ARCH.md = component contracts (hub API, gateway, candidate format, verifier, orchestrator, event schema, volumes).
- Steve: no ground-truth poses exist → no held-out-photo metric; verifier = binary LLM judges + code floors. Hard problem (2) is the bet itself; agents may use feed-forward pose models.
- Chalk Devin pane closed; Chalk not used for now.
- Launched 4 Devin builders (Rex panes): hub (+gateway), verifier (+tiles, baseline), orchestrator (+skills), frontend. Target: overnight run launches ~21:30 PST.

## 2026-12-05 16:35 PST — Correction + repack pilot verified (wild-desert)

Bug found + fixed: `tarfile.addfile` copies the TarInfo, so `info.offset_data` was 0 for every
member — the earlier `ranged_members` (~1000 files/s) measured repeated preads at offset 0, i.e.
cache hits, NOT true ranged reads. Indexes now computed arithmetically
(`tar.offset - padded_size` after each addfile). The 8 pilot tiles on `cityzero-sf` were rewritten
with correct indexes and verified: `repack.py --verify` preads first/mid/last member of each tile
and confirms JPEG magic — all pass.

Corrected numbers (pack_diag re-run, correct offsets, `first_member_jpeg: true` on all shards):
- shard member pread, 16 proc: **643–831 files/s, 197–245 MB/s** (was ~1000 inflated).
  Still 3.5–4.5× the naive mirror (183/s) and needs zero staging.
- shard stream: 725–1313 MB/s this run (shards read ~1 min after write — backend-warm;
  earlier colder samples were 141–384 MB/s; treat ~140+ MB/s as the cold floor).
- pack reads: 335–426 files/s per container (4 concurrent); untar → /tmp ~2000–2500 files/s (warm).
- Pilot repack on the real volume (`repack.py --limit 8`, 8 containers): 8000 files / 2.1 GB
  → /tiles/tile-XXXX.{tar,index.json} + tiles.json manifest on `cityzero-sf`. ~40 s wall including
  cold starts; per-container read 188–292 files/s.

Repack design as run: `gpu/repack.py`, 576 equal-count GPS tiles (lat-band→lon sort of
sf_image_ids_coords.json; sizes 450–1000 imgs, most exactly 1000 ≈ ~300 MB), uncompressed tar +
{name:[offset,size]} index. Idempotent on index.json; retries=2; max_containers=16 CPU, 0 GPUs.
Estimated full run: 575,450 files at ~250–400 files/s/container × 16 ≈ 3–5 min compute, <$1.
Awaiting woolly-gong go-ahead for the full 576-tile run.

## 2026-12-05 17:35 PST — Model API: vision + rate limits + billing test

- Vision: Modal Model APIs list vision-capable models incl. our DeepSeek V4.1 Flash 1017, Kimi K3.1 Pro, Qwen3.8-Max VL, GLM 5.4, Muse Spark Open → verifier judges stay on Modal, no external keys.
- Billing test (Steve can't see earlier calls in usage): 3 burst runs from a Modal Function (app zerosearch-usage-burst, 00:29–00:33 UTC) against zerosearch-ds41-flash, 200 calls each at 32 concurrency.
- **Rate limit:** only 33/200 succeeded; rest HTTP 429 at 32 concurrent. Shared Model API limits are per model per workspace → a 20+ agent population on one model will be throttled. Mitigations: spread agents over several models (each has its own limit), retries with backoff in Pi, ask Modal for higher limits, or a dedicated endpoint (costs GPUs).
- GPU policy (Steve): agents request a GPU size, gateway grants/downgrades/queues by capacity; L4 default, H100 only for scale tests of verified winners.

## 2026-12-05 17:50 PST — Billing visibility, Model API concurrency limit

- Usage incl. LLM tokens IS visible: `modal billing report --start 2026-12-01 --end 2027-01-01 --csv > report.csv` (Steve confirmed tokens show).
- Concurrency probe on zerosearch-ds41-flash (48 calls each): conc 2/4/8 → 100% ok; conc 16 → 47/48 (one 429); conc 32 → ~17% ok. ⇒ ~16 in-flight requests per model per workspace. Limits page: modal.com/settings/limits → "Model API limits". Plan: ≤12 in-flight per model, spread agents over several models, backoff+jitter on 429 (honour Retry-After for uncached_input_token_limit).
- "build.smoke" containers failing to start (Modal alert email) → sent to image Devin (rapid-skink).
- Frontend redesign requested by Steve (research-tool aesthetic: Distill/Observable/W&B/Perfetto).

## 2026-12-05 16:36 PST — hub + gateway DEPLOYED and e2e-verified (spunky-flamingo)

- **`zerosearch-hub` ASGI live**: https://stiven-martinez--zerosearch-hub-api.us-east.modal.run — all ARCH routes (POST/GET /events, /agents, /archive + /archive/search, /budget/<id>, POST/GET /killswitch, /leaderboard). Auth `X-Zerosearch-Token` = Modal Secret `zerosearch-token` (created; local copy `~/.config/zerosearch/hub_token`). Storage: Volume `zerosearch-hub` (events.jsonl + archive.jsonl, commit-per-write) + Dict `zerosearch-hub-state` (agents, spend, candidates+Elo vs champion, archive index, killswitch, hub_url, budget_cap_usd=30). One container, asyncio lock = single writer.
- **`zerosearch-gateway` live**: https://stiven-martinez--zerosearch-gateway-api.us-east.modal.run — `run_experiment` Function + `POST /run`/`GET /run/{id}`/`POST /run/{id}/cancel`/`GET /slots` for token-holding sandboxes. Enforcement: killswitch → hidden tiles (`zerosearch-private:/hidden_tiles.json`; `allow_hidden` param for verifier) → tiles.json validation (skips if absent) → budget (est = rate×count×timeout) → ≤8-GPU semaphore via Dict `zerosearch-gpu-slots` conditional-put leased slots (stale leases reclaimed). GPU decision policy per woolly-gong: L4 default, L40S mid, A100/H100 only after a passing verdict; `gpu_decision` events logged; `justification` param added (ARCH.md updated). Cost = rate×count×worker seconds; rates L4 .74 / L40S 1.99 / A100-80GB 2.69 / H100 4.29 $/h, cpu flat .10.
- **Workers use the prebuilt `image/base.py` image** (rebuilt tail from `_compiled`: `rm -rf /root/.local/share/mamba` + git repos — Modal's micromamba uv-injection otherwise aborts; base.py's add_local_python_source must stay last). Fallback: `ZS_PREBUILT_IMAGE=0` deploy.
- **Runs volume layout**: `zerosearch-runs` root = `<agent_id>/<exp_id>/`; mounted at `/runs`. Worker runs `python run.py --tiles a,b,c --work-dir /runs/<a>/<e>`, artifacts under `out/`, log `run.log`.
- **E2E verified**: cpu + 1×L4 experiments through HTTP API; events/cost/budget recorded; killswitch rejects; slots released; verdict/promoted update leaderboard (Elo). Orchestrator already posting real agent_spawned events.
- Code: `hub/app.py`, `gateway/app.py`, `hub/README.md` (client snippets).

## 2026-12-05 17:55 PST — Orchestrator built + first dry run (spunky-plover / Devin)

- `orchestrator/` deployed as Modal app `zerosearch-orchestrator`: `run_orchestrator(config)` is a spawned 24h function holding population state. Reuses `sandbox/` image + adds `orchestrator/driver.py` — a bidirectional Pi-RPC driver (stdin: prompt/steer/follow_up/abort/new_session/shutdown/ping; stdout: all Pi records + ready/settled/heartbeat). Verified locally end-to-end.
- `orchestrator/zs` = stdlib CLI installed in every agent sandbox: `zs archive search|post`, `zs event(s)`, `zs agents|leaderboard|budget|killswitch|tiles`, `zs experiment run --exp-id E --gpu L4 --tiles t --timeout s` (gateway `POST /run` + poll `/run/<call_id>`), `zs submit --exp-id E`. Config `/etc/zs.json` + env fallbacks.
- GA: islands (slot round-robin), explore→exploit annealing to deadline 2026-12-06 11:00 PST (0.8→0.15), parent = softmax over leaderboard rating (same-island pref, 20% migration), 40% idea-level crossover (two parents' method.md merged into new brief), 2 random skills + contrarian on plateau (best rating stale >45 min), 10 seeded research directions from PROBLEM.md.
- Goal checker: DS4.1 Flash call per settled turn → met/not_yet/impossible + reason fed back as next prompt. Watchdog: 5 min silence → steer nudge (×2) → kill. Turn cap 40 → generation ends. Killswitch polled every 30 s, kills all sandboxes. All lifecycle events → hub.
- Rate limits (woolly-gong's 17:35 note): Pi retry settings bumped per agent (maxRetries 8, provider 6, up to 120 s); orchestrator LLM calls retry w/ exp backoff+jitter, per-model in-flight semaphore (4), `llm_429` findings to hub; agents spread over `model_ids` pool round-robin. Created shared endpoint `zerosearch-agent-glm` (zai-org/GLM-5.3-Flash, live) — hostname `stiven-martinez--ep-zerosearch-agent-glm-server.us-west.modal.direct`.
- Dry run (2 agents, 2 islands): sandboxes+driver+prompt worked from inside the function; agents were doing real work (a1 pip-installed numpy into /runs in 4 min). Run ended early because hub killswitch was ON at 00:35:42Z — orchestrator honored it correctly. Relaunch pending killswitch off + gateway URL.

## 2026-12-05 16:45 PST — FULL REPACK DONE: /tiles/ on cityzero-sf, verified (wild-desert)

On woolly-gong's go-ahead (k-d tiles, additive-only, ≤12 CPU containers), ran `gpu/repack.py`:
- **1024 tiles** (k-d split on lat/lon — median of the wider span until ≤1000 imgs; leaves landed
  at 561–562 imgs ≈ ~170 MB each; median bbox ≈ 0.0028° × ~0.002° — spatially compact).
- **575,450 / 575,450 members, 0 failures, 0 empty tiles** (`verify_counts`).
- **51/51 random members byte-equal to sources** (`verify_members`, 51 tiles sampled — my sampler
  drew ~half the intended 100; verdict stands).
- Manifest `/tiles/tiles.json`: `{"tiles":[{id,count,bbox,centroid,parent,tar,index}],"tree":[{id,
  count,bbox,centroid,parent,children}]}` — 1023 internal nodes give the tile→district→city merge ladder.
- Layout: `/tiles/tile-XXXX.tar` (uncompressed, members `<id>.jpg`) + `tile-XXXX.index.json`
  ({name:[offset,size]}) + `tiles.json`. `/images` untouched.
- Perf: ~7 min wall (ramp + one preemption stall ~3 min), cumulative 1463 files/s <1500 alert —
  NOTE marginal rate late-run was ~2–3k/s; cumulative dragged by staggered starts. Worst single-tile
  read 87 files/s. ~14 CPU containers peak, 0 GPUs. Writes 173.7 GB.
- One container preempted mid-tile; Modal restarted it; idempotent index check made retry safe.
- Cleanup: all containers stopped, scratch volume `zerosearch-gpu-probe-scratch` deleted.
- Reading a tile now: stream ~140–380 MB/s cold floor (higher when backend-warm); member pread via
  index ~650–830 files/s zero staging; untar ~2000 files/s warm. vs naive mirror ~183 files/s.

Reader recipe for consumers: mount `cityzero-sf` read-only; open `/tiles/tile-XXXX.tar`; pread
(offset,size) per `.index.json` for subsets, or `tar -xf` for whole-tile staging.
Next pending woolly-gong specs: proxy tiles, verifier. buoyant-betta (verifier) notified of schema.

## 2026-12-05 18:10 PST — SubQ overflow provider

- Modal Secret `subq-api` (SUBQ_API_KEY) created from .env (dedicated key, value never displayed; quotes stripped). .env added to .gitignore. Auth verified from a Modal Function.
- SubQ: https://api.subq.ai/v1, OpenAI-compatible; subq-savant-latest (4M ctx, text+image, very cheap), subq-1p2-medium.
- Policy (Steve): a new worker that gets 429 on its first Modal LLM call is (re)started on SubQ. Sent to orchestrator Devin.
- Repack done: 1024 tiles (~561 imgs), /tiles/tiles.json + tree, 575,450 verified.

## 2026-12-05 16:45 PST — Frontend v2 live, wired to hub

- `frontend/` redesigned per Steve feedback: light research-tool style (paper bg, hairline rules,
  self-hosted IBM Plex Sans/Mono, small-caps labels, one accent, tabular nums, sparklines,
  Perfetto-style agent lanes, hero champion-rating curve with promotion annotations).
- Deployed: https://stiven-martinez--zerosearch-frontend-web.us-east.modal.run — LIVE hub data
  flowing via `/api/*` httpx proxy (injecting `X-Zerosearch-Token`). `/api/health` →
  `{ok:true, hub:true, auth:true}`. Redeploy: `cd frontend && uv run --with modal modal deploy app.py`.
- Modes: live poll every 2s (`/api/events?since=`, `/api/agents`, `/api/leaderboard`); `?demo&speed=N`
  replays `static/fixture.json`; auto-falls back to fixture when hub unreachable.
- Handles real hub shapes: agents `status:"running"`→alive, `spent`→spend; verdict `payload.rating`
  drives champion curve; leaderboard `champion`/`candidates`; method.md via
  `/api/runs/<agent>/<exp>/file?path=out/method.md` (click leaderboard row).
- Gotcha: add_local_dir snapshots statics at deploy — cached CSS/JS in browsers needed ?v=N bust
  (index.html links carry `?v=3`). Bump on future redeploys if styling looks stale.

## 2026-12-05 17:20 PST — orchestrator: SubQ failover verified + dry run 2 results
- **SubQ failover works e2e**: forced real 429 on ds41-flash (40-thread burst inside
  sandbox) → driver `provider_switch` event → `abort_retry`→`set_model
  subq/subq-savant-latest`→re-prompt "Continue where you left off" → turn completed
  on SubQ, full history kept in-session. Gotcha: bad model id → fast 404 "unknown
  inference model", NO auto_retry_start (failover only triggers on real rate-limit).
- Driver: `orchestrator/driver.py`, provider block `sandbox/subq_provider.json`
  merged in `pi_sandbox.pi_config_files()`; sandboxes mount Secret `subq-api`
  (SUBQ_API_KEY). Rate-limit markers: 429|rate.?limit|too many|quota|concurrent.
- Dry run 2 (call fc-01M94CJCZ1J81GRD91N8XFSR7Y): exploit path fired on gen-0
  (parent=e2e-test, champion gpu-1b rating 1516). a1-g0-002 (ds41, explore) ran
  probe4-7/v1-sanity/v2-stitch through gateway (~$0.03 hub spend); a0-g1-001 (GLM,
  exploit) iterating e1-vggt-mini (188s errors). Agents' first turns run ~30+min —
  goal checker only fires per settled turn, none yet.
- Orchestrator redeployed with failover + per-model spread (ds41-flash +
  ep-zerosearch-agent-glm) + 429-backoff llm.py. Overnight run to follow with
  bigger population.

## 2026-12-05 18:45 PST — Rate limits: confirmed no increase; tiles to Codex

- Modal staff (Discord, 4:56 PM): shared Model API limits (16 concurrent per model) can't be raised; alternative is a dedicated Endpoint billed by GPU time (uncapped rate, but uses our ≤10 GPU cap). Decision: no dedicated endpoint; capacity = several shared models × ~16 in-flight each + SubQ failover (verified e2e).
- Tile selection moved from verifier Devin to Codex (seasoned-sumac); my scatter plots showed dev 0004/0005/0006 = one road's strips, 0245/0240 single roads. Plots: verifier/tile_maps/.

## 2026-12-06 ~01:15 UTC — GPU smoke PASS on L4 (Devin/rapid-skink)

- All checks green on one L4: torch cuda 8.9; gsplat rasterize (184.6s first call — kernel load); VGGT-1B 8 imgs 23.7s; MASt3R pair 11.1s; colmap GPU SIFT 216,679 kpts / 20 imgs (3.4s) + GPU match 190 pairs (2.4s); glomap mapper rc=0, registered 5/20, 4.7s.
- colmap 4.x flags: `--FeatureExtraction.use_gpu` / `--FeatureMatching.use_gpu` (3.x `SiftExtraction.*` names are gone).
- **glomap↔colmap4 schema break + shim:** conda glomap 1.2.0 statically links colmap 3.13 → `Database::Open` SIGABRTs on 4.x dbs (`pose_priors` schema changed: 4.x `pose_prior_id`/`corr_*` vs 3.x `image_id`). Workaround verified: `DROP TABLE pose_priors` + recreate 3.x-layout empty table before `glomap mapper`. In `image/gpu_smoke.py::check_colmap_glomap`. Any pipeline doing colmap-4 extract → glomap must apply it.
- Image picking: shard dirs are md5-hashed so random picks never overlap — use `coordinates/download_metadata.json` (`downloaded_ids`→lat/lon) to cluster. GPS-cluster pick now in `_pick_images`.
- EGL/GLVND headless GPU SIFT: `libegl1`+`xvfb`+nvidia vendor JSON `10_nvidia.json` added to `base.py` (late layers).
- `base.py` tail now removes `/root/.local/share/mamba` — fixes Modal uv-injection abort on conda images (gateway no longer needs to rebuild the tail; coord w/ spunky-flamingo).

## 2026-12-05 17:25 PST — `zs lit` tool + lit-review/old-ideas-remix skills (contented-rocker)

- `orchestrator/zs`: new `lit` subcommand, stdlib-only, no keys.
  - `zs lit search "<query>" [--n 10] [--fresh]` → arXiv API + Semantic Scholar
    (`/graph/v1/paper/search`, anonymous), merged + deduped by arXiv id/title → JSON
    `{title, year, arxiv_id, abstract(~600c), code?}` (code = GitHub/PwC URL scraped
    from the abstract).
  - `zs lit read <arxiv_id>` (accepts ids, `arXiv:` prefixes, abs/pdf URLs) → abs-page
    title+abstract plus method section from `arxiv.org/html/<id>` trimmed to 6000
    chars; falls back to full text, then PDF via pymupdf (`fitz`, present in the
    research image only), then abstract-only.
  - Politeness: per-host stamp files throttle to ≤1 req/s, 429 backoff ×3. Cache in
    `ZS_LIT_CACHE` (default `/tmp/zs-lit-cache`); searches cached 7d, reads forever.
  - Works with zero hub config — `lit` never touches ZEROSEARCH_TOKEN.
- `orchestrator/ga.py`: `old-ideas-remix` added to SKILL_POOL. `briefs.py`: `zs lit`
  mentioned in the tools block. `skills/lit-review` rewritten around `zs lit`;
  `skills/old-ideas-remix` new (remix 2 mechanisms from 2 different older papers —
  classic SfM, Rome-in-a-Day, skeletal graphs, VO, GPS-aided BA; `finding` citing
  both papers before implementing). spunky-plover notified on Murmur.
- E2E verified in a real Modal Sandbox (`pi_sandbox.build_image()` +
  `create_sandbox`, no model — egress only; `zs` copied to /usr/local/bin/zs like
  `core.py` does). Output tails:
  - `zs lit search 'hierarchical structure from motion large scale' --n 5` → 5 JSON
    results; first: `2609.04718` "HiSfM: Disambiguating Structure-from-Motion via
    Scaffold-Anchored Hierarchical Reconstruction" (2026), code link
    `https://github.com/3dv-casia/HiSfM`. (S2 anonymous pool was 429ing → arXiv-only
    hits this run; merge path exercised locally.)
  - `zs lit read 2609.04718` → `"section": "III Methodology"`, `"source": "html"`,
    `"chars": 6000`; tail: "...edge-disjoint spanning trees ... Tutte–Nash-Williams
    theorem ... intra-community edges to connect these skeletal nodes into a single
    connected subgraph withi"
  - Second `zs lit read` → `"cached": true`. Old-paper path (`cs/0501001`, no method
    heading) verified locally → `(full text)` with site chrome stripped.

## 2026-12-05 17:30 PST — orchestrator: ARTEX selection, progress events, cadence fixes
- **ARTEX parent selection** (woolly-gong spec, supersedes stepping_stone): `zs archive
  post` now also emits a `finding` event (new `--exp-id` flag; archive posts never
  reached the events stream before). Agents must write `out/summary.md` <=300w
  (tried/measured/why) with every candidate. `core._select_parent` = 1 LLM call over
  last 40 findings + verdicts; fail-verdict exps are pickable; non-candidate picks get
  synthesized parents (method.md off /runs). Every pick emits `selection` event
  {picked_exp, picked_agent, reason, method: artex|softmax-fallback} for the Main-agent
  page. Unit-tested: leaderboard pick, off-board pick, softmax fallback.
- **Progress + cadence**: orchestrator emits `progress` event per agent every 4min
  {turn, turn_age_s, silent_s, activity, nudges}; watchdog tick is now time-based
  (busy agents streaming tool calls never hit queue timeouts). Prompt requires small
  steps per turn; 45-min soft-cap sends a wrap-up steer. Run 2 showed agents never
  settled turn 1 (60+min turns) — this is the fix.
- **e1-vggt-mini root cause** (188s errors): run.py pip-installed torch+vggt for
  ~150s (image already has /opt/vggt + weights on HF_HOME=/weights/hf; pip 'vggt'
  doesn't exist), then crashed: `pose_encoding_to_extri_intri` needs image_size_hw.
  Both facts now in the agent brief (no pip-install rule + VGGT API signature).
- Contented-rocker added `zs lit` (arXiv+S2, stdlib, cached) + old-ideas-remix skill.
- Run 2 confirmed population backfill works (drivers hit --agent-max-seconds 1800,
  new agents spawned). Scale-up held until Steve OKs + verifier live (ch-verif was
  redeploying 01:26Z; only e2e-test verdicts so far).

## 2026-12-06 ~01:35 UTC — glomap shim baked into image; gateway redeployed (Devin/rapid-skink)

- `/opt/zs/` added to `base_image` (source `image/zs/`): `glomap` wrapper + `README.md` (colmap 4.x flag names, GPS-cluster picking, weights/HF_HOME, EGL notes). `/opt/conda/bin/glomap` is now a symlink to the wrapper; real binary = `/opt/conda/bin/glomap-real` (stays in bin for its $ORIGIN/../lib RPATH). Wrapper auto-shims pose_priors (4.x→3.x layout) on `--database_path` before exec — verified: all 3 glomap_probe invocations rc=0 on unmodified 4.x dbs.
- `gateway/app.py` `_experiment_image` now uses `zs_base.base_image` directly (tail rebuild dropped — mamba-root fix + EGL + zs are in base.py). Redeployed `zerosearch-gateway` (modal 1.7.0); E2E L4 via HTTP API: POST /run → run.py on L4 in 6.09s, torch cuda=True, glomap wrapper live, $0.0013, events logged. Test dir `zerosearch-runs:/e2e-test/gpu-2/`.
- Latest image id: `im-0jB6ZXAzGcM1paQ3vf7eq2`; canonical import stays `from base import base_image` (`image/base.py`).

## 2026-12-05 17:49 PST — verifier: leak-scrubbed events, champion-0 bar, baseline fixed + deployed
- **zerosearch-verifier deployed** (`modal deploy`, app `zerosearch-verifier`). verify() callable by name: `modal.Function.from_name("zerosearch-verifier","verify").remote(agent_id, exp_id)`.
- **Leak controls**: hub `verdict` events carry ONLY {pass, beats_champion, rating, reason} — generic codes (rerun_failed:<status>, floor_failed:splat|registered_fraction|degenerate_cameras, below_baseline, judge_failed). verify() return same. Hidden ids/judge answers/stderr → `zerosearch-private:/verify_detail/<agent>/<exp>.json` only. Hidden re-runs (`verify_exec`) write outputs+run.log to `zerosearch-private:/verify/...` with runs mounted RO; billed to verifier accounting (cost_usd), not agent $30. Tile manifests owned by seasoned-sumac; verifier reads hidden list from `zerosearch-private:/hidden_tiles.json` (tolerant parser) with private_vol.reload() each verify.
- **Pass bar** (woolly-gong): pass = floors AND registered_fraction >= max(0.30, 1.25 x champion fraction on that tile) AND LLM checklist majority AND faithfulness majority ([real|render] pair strips at registered cams, "same place?"). Promotion only on A-vs-B majority vs champion (randomized order, 3-model panel GLM/QwenVL/Kimi on Modal Shared Endpoints; whole-word YES/NO + A/B parsing). Champion carries per-tile fractions; promotions raise the bar.
- **Baseline v0** (`verifier/baseline/run.py`, staged as agent `baseline/v0`): untar -> GPS farthest-point subsample 96 -> VGGT-1B poses+pointmap -> conf-init 40k gaussians -> gsplat 12k iters -> splat.ply+cameras.json+method.md. 209s A100 (~$0.16), 96/562 registered (17%), floors PASS. Render bug found+fixed: uniform 0.05 scales caused ~3000-splat overdraw per pixel (flat haze); now nn-spacing scale init (40k pts) -> real convergence (loss 0.61->0.15), recognizable blurry-scene renders.
- **Champion 0 seeding**: seed_champion() re-runs baseline on all 6 hidden tiles via verify_exec, stores fractions privately as the reference bar.

## 2026-12-05 17:56 PST — orchestrator: giga-brain ARTEX + attention events + spend watcher
- Dedicated shared endpoint `zerosearch-orch-kimi` (moonshotai/Kimi-K3.1-Pro,
  ep-IRaO3tRHReyUd9oBaz5aYg, live). New flag `--orchestrator-model-id` (default the
  kimi hostname) used ONLY in `_select_parent`/`pick_promising` (reasoning_effort
  high, max_tokens 4096); never in agent --model-ids. Failover: Kimi→SubQ savant
  (api.subq.ai, SUBQ_API_KEY mounted on the orchestrator function)→softmax;
  {"exp_id":null} is a valid no-pick (no failover), null return = call failure.
- `attention` events per ARCH.md, deduped ≤1/30min: llm.chat flags 401/402/403 +
  credit/quota bodies; ARTEX exhausted → warn; spawn crash-loop ≥3 → critical;
  global spend watcher (hub spend sum, 10min cadence) warns 50/80%, auto-killswitch
  + critical at 100% (`--global-budget-cap`, default 150 — OVERNIGHT.md says $150).
- contented-rocker added `zs lit repos`/`zs lit repo` (GitHub, no token) and
  `zs attention`; both now in briefs.py tools block.
- OVERNIGHT.md (woolly-gong): 12 agents/3 islands, ds41-flash+glm5.4+qwen3.8-max,
  checker glm-5.3-flash, budget-cap $4/agent, agent-max-seconds 2700, ~220 agents/
  night, verifier ≤1 cand/agent + 1/3min. Launch ~21:30 PST pending Steve's OK.

## 2026-12-05 18:10 PST — orchestrator: billing-backed spend watcher + renames
- `zerosearch-orch-kimi` confirmed Shared Endpoint (per-token billing, no idle GPU cost).
- Spend watcher now uses `modal.Workspace.from_context().billing.report(start=today
  UTC, resolution='h')` — real workspace total (GPU+CPU+endpoint tokens; today's
  total ~$4.81 at check time). Hub agent-spend sum kept as fallback. Note: SubQ is
  external, not in Modal billing.
- Renamed "artex"→"main_agent" in `selection` event method + all identifiers
  (frontend notified; seasoned-sumac + ceaseless-lagoon).
- Perplexity MCP confirmed shipped: mcp.json via pi_config_files, `perplexity-api`
  secret optional-mounted on agent sandboxes; briefs mentions it.

## 2026-12-05 ~18:30 PST — woolly-gong: review fixes handed to a new Codex pane
Review found launch blockers (no verify dispatch on candidate_submitted; 30% coverage bar vs 64-image defaults; hub cap still $30; killswitch clearable by event; --dry-run no-op; colliding agent ids; unfrozen code). New Codex session (block 01a24917-f82d) owns all 5 fixes + a 2-agent/$10 test launch proving submit→verdict. Brief: scratchpad codex-fixes.md. Overnight plan: orchestrator/OVERNIGHT.md (12 agents, $4/agent, $150 cap, main agent Kimi K3.1 Pro, checker glm-5.3-flash) — awaiting Steve's go after the test launch.

## 2025-12-05 18:35 PST — final_run.py + seed ideas (spunky-plover)

**orchestrator/final_run.py** (10:00 Sunday step) written + unit-verified:
- Drives everything through the gateway (no direct GPU). Resolves method run.py
  from leaderboard champion (or --method agent/exp / --method-dir), stages
  per-tile exp dirs on zerosearch-runs (`<final>-nb-<tile>`), runs ≤4 parallel.
- Neighbourhood: --node (tiles.json tree node, leaf-parents hold 2 tiles) or
  --n-tiles centroid-adjacent; hidden tiles excluded via zerosearch-private
  hidden_tiles.json (readable via `modal volume get`).
- Merge = gateway run in the research image: per-tile GPS similarity anchor
  (PCA plane -> GPS meters, chirality fix on SVD basis), shared-image Sim(3)
  refinement (BFS from largest tile, applied only if it reduces border error),
  gaussian dedup in 0.25m voxels, merged cameras.json/splat.ply/method.md/
  summary.md + flythrough frames (verifier-style PCA trajectory + gsplat).
- Verified: synthetic 2-tile merge, different recon frames -> 0.0000m GPS
  residual on all 20 merged cams. --dev-test = baseline on 3 adjacent dev
  tiles, ≤2 L4, $5 cap. E2E test waits for seasoned-sumac's preflight to finish.

**SEED_IDEAS.md wired**: new seeds.py parses per-island ideas + main-agent
notes; gen-0 explore spawns get one idea round-robin per island injected as
"starting hypothesis (abandon if evidence says so)"; notes appended to the
pick_promising prompt (Kimi + SubQ paths). --dry-run now logs composed prompts.
Verified locally: islands get their own pools, rotation advances.

**Spend watcher**: Codex landed launch-scoped `_total_launch_spend` (billing
API since launch start + hub sum fallback) — confirmed, not duplicated.

Holding: no orchestrator redeploys/launches until seasoned-sumac's 2-agent
preflight completes (msg ae2621dd sent re: tree edits).

## 2025-12-05 18:47 PST — final_run.py correction applied (spunky-plover)

Per woolly-gong (Steve correction): the final run tests the METHOD at scale,
not our merge. final_run.py default is now ONE gateway run of the champion's
frozen run.py with --tiles over the whole neighbourhood (A100-80GB default,
H100 allowed, 7200s timeout, $40 flag) + a render-only flythrough job.
--merge-fallback keeps the per-tile + GPS-anchor/Sim(3)-refine/dedup merge
path for when the champion can't handle >1 tile. briefs.py now states the
contract explicitly (run.py must accept many tile ids, neighbourhood scale,
large GPU); scale-test SKILL.md points at the same final-run contract.
Both worker scripts compile; dry-runs verified for both modes.

## 2026-12-05 18:35 PST — pre-launch review and two-agent preflight (seasoned-sumac)

- Deployed the hub, gateway, verifier, orchestrator, and frontend fixes. The hub records queued, running, and done verification state by experiment id. It selects the highest-coverage eligible submission per agent, spaces claims by 180 seconds, and permits two retries after a confirmed dispatch rejection. Unconfirmed dispatch responses retain their claim to avoid a duplicate Modal input. An isolated Modal hub passed the throttle, retry, deduplication, budget, and killswitch checks. A false event could not clear the switch.
- Verification now snapshots the full submitted directory in private storage, replays its code with no private or public runs mount inside the network-isolated candidate sandbox, and caches the result. A/B uses a same-tile champion and a similarity transform fitted to shared image poses. Six matched viewpoints aligned correctly under a known transform using real dev cameras. Six L4 render pairs of the same dev splat had zero pixel MSE. The six-tile hidden champion finished seeding during the preflight, after the live verifier selected its comparison inputs, so the live verdict contained no hidden A/B comparison.
- Launch `9a5661fb76794728b3498aabc50c490a` ran 17m 40s with two agents, a $10 global cap, a $4 hub per-agent cap, and at most two preflight L4s. Both agents and their experiment paths used launch-prefixed ids. Dry run exited locally before a Modal call. The spend watcher subtracts the launch-time opening hourly billing balance and uses current-launch hub costs as a floor.
- The L4 smoke candidate `9a5661fb76794728b3498aabc50c490a-a0-g0-001-smoke-vggt` registered 180/562 public dev images. Using 168 of those registrations, the CLI correctly refused submission and requested at least 169. The full candidate submitted at 02:22:10 UTC, dispatched at 02:22:14 UTC on attempt one, and produced a `judge_failed` verdict at 02:32:51 UTC after hidden replay and 40 renders. Both executions confirmed the private mount was absent. The frozen script checksum matched the submission. A second call returned the cached result, with one dispatch and one hub verdict still recorded.
- Chrome DevTools confirmed the submission and verdict in the live Activity feed. The frontend was redeployed to fix a scroll-anchor exception that stopped polling. The hub recorded $0.216481 in launch-attributed experiment and verification costs.
- The real killswitch was set ON at 02:34:45 UTC to stop the test. Both agents exited by 02:35:05 UTC. The orchestrator, Pi sandbox, gateway, and verifier apps were stopped with zero tasks. The hub and frontend remain available.

Post-run inspection of the private verdict confirmed that the candidate passed the code floors and reached the vision panel. It received zero YES votes for street realism (23 valid votes), coherence (24), artifact cleanliness (20), and faithfulness (3). The hidden A/B check was absent because the champion was still seeding when the verifier selected its inputs.

## 2026-12-05 18:50 PST — verifier: champion seeded on 6 hidden tiles; FROZEN for launch
- **Deployed**: ap-uZTyCN1eRdQYW3XPBbofjp (`modal deploy`, 18:35). Call: `modal.Function.from_name("zerosearch-verifier","verify").remote(agent_id, exp_id)`. WARNING: `modal run app.py::<fn>` on this name supersedes/kills the deployment — use a differently-named ephemeral app for tests.
- **Champion 0 = baseline/v0** on all 6 hidden tiles (tile-0045/0141/0558/0325/0237/0949): registered fraction 0.1708 each (96/562 subsample cap). Pass bar per tile = max(0.30, 1.25x champion) = 0.30. Champion renders: `/private/renders/champ0--baseline--v0--v{0..5}/`; outputs `/private/verify/baseline/v0--v{0..5}/out`.
- **Anisotropy clamp** in `render.render_poses` (shared raster path): per-splat scale ratio capped 8:1 — kills needle streaks on offset views; applies identically to candidates + champion (A/B fair). Champion re-render std 0.324, 0 blanks — still soft, beatable floor.
- **attention events wired**: judge endpoint 401/402/403 + quota/credit errors -> `attention` per model; any verify() crash -> `attention`; dedupe 30min/source+msg in state.json.
- **First real verify ran** (agent `9a5661fb...-a0-g0-001` exp `smoke-vggt`): floors PASS (32% reg), all judges NO (renders bad), verdict fail `below_baseline` path works end-to-end, cost $0.057.
- **Handed to seasoned-sumac** (owns pre-launch fixes): same-street A/B already impl'd (`_render_matched_pair`+`matched_poses` Sim(3) on shared images, per-tile champion splat); NOT done: frozen replay (verify_exec reads run.py live + mounts private_vol writable — run.py could ls /private/renders for tile ids; fix = container-local WORK_DIR + copy-out), idempotent verify on exp_id. Verifier edits/redeploys frozen per woolly-gong.

## 2025-12-05 18:58 PST — log-everything audit + fixes (spunky-plover)

Fixed (orchestrator side):
- Full Pi RPC record stream now persisted per agent: /runs/<agent>/session/rpc.jsonl
  (every raw driver line, append). Pi session JSONL copied out of the sandbox to
  /runs/<agent>/session/*.jsonl at every settled turn AND at retire/kill/crash
  before sandbox termination. runs volume committed every progress tick (4min)
  and on session copy.
- Every orchestrator LLM call (goal checker + main-agent + SubQ) logged to
  /runs/<launch>/orchestrator_llm.jsonl: model, base, system+user prompts,
  response, latency_ms, usage tokens, attempts, error. llm.set_log_path wired
  in Orchestrator.__init__.

Confirmed already-covered (checked, not mine to change):
- gateway run.log = full stdout+stderr merged, on /runs + commit; run.py + outputs
  in exp dir; gpu_decision/experiment_started|finished events w/ cost.
- hub events.jsonl + archive.jsonl append-only on zerosearch-hub, commit per post.
- verifier verify_detail/<agent>/<exp>.json on zerosearch-private: tile_results
  (judge answers, floors, render stats), Elo state, render dirs.
- 18 hub.event sites cover spawn/skills/selection/nudge/kill/finish/progress/
  provider_switch/budget/attention/goal_check.
- Backup: `modal app logs zerosearch-orchestrator` (and -hub/-gateway/-verifier)
  exports container logs.

## 2025-12-05 19:30 PST — log-everything round 2 (spunky-plover, launch precondition)

New gaps closed:
- Orchestrator→agent commands now IN rpc.jsonl (dir:"cmd" records) — prompts,
  steers, aborts, shutdowns were previously sent but never persisted. rpc.jsonl
  is now a full bidirectional transcript.
- driver.stderr.log per agent (was drained to /dev/null) — driver tracebacks
  and Pi-level errors survive.
- orchestrator.log moved /tmp → /runs/<launch>/orchestrator.log (container was
  ephemeral; runs volume commits every 4min tick).
- hub/app.py: server.jsonl on zerosearch-hub volume — access_log middleware
  records EVERY request (method/path/status/ms, incl 401s+500s) plus
  verification_dispatch, verification_update, event_rejected (409 conflict),
  event_deduped, apply_event_error. Commits eagerly for mutations, throttled
  10s for access lines so polling doesn't hammer the volume.

Full persistence map:
- /runs/<agent>/session/{rpc.jsonl,driver.stderr.log,*.jsonl} + exp dirs + run.log
- /runs/<launch>/{orchestrator.log,orchestrator_llm.jsonl}
- /hub/{events.jsonl,archive.jsonl,server.jsonl}
- zerosearch-private: verify_detail/, render dirs
- modal app logs as container fallback

## 2025-12-05 19:50 PST — log-everything round 3 (spunky-plover)

- gateway/app.py: new durable /runs/gateway_log.jsonl — run_submitted (full
  args incl. tiles+justification), run_rejected for EVERY silent path
  (invalid_id/deadline/invalid_gpu/rejected_hidden_tiles/unknown_tiles/
  no_run_py/gpu_unavailable/stopped; killswitch+budget had events already),
  run_finished (status/cost/seconds/call_id/granted_gpu/events_logged), and
  event_post_failed records the FULL lost event when the hub is unreachable.
  Rejections still return the same result dicts; no API change.
- verifier: judge raw replies -> verify_detail["judge_replies"] (verbatim,
  endpoint+raw only; unparseable + endpoint-error nulls included). Private
  volume only — replies can leak hidden-tile details.
- final_run.py: final_run_summary.json pushed to /runs/<final_id>/ — mode,
  tiles, call_ids, per-tile/merge/render results, total spend.
- core.py: each agent's generated Pi config (settings/models/mcp.json) also
  written to /runs/<agent>/session/config/ — was sandbox-only before.

## 2025-12-05 20:05 PST — full commit to GitHub + final logging round (spunky-plover)

- Everything committed+pushed: ba71e3b on main (SomeoneElseSt/zerosearch), 125
  files. .env/.venv/__pycache__/node_modules gitignored; no secrets staged.
- Container stdout+stderr now teed to volumes: /hub/stdout.log,
  /runs/<launch>/container_stdout.log, /runs/gateway_api_stdout.log,
  /private/verify_logs/<agent>-<exp>.stdout.log, and per-experiment
  /runs/<agent>/<exp>/gateway_fn_stdout.log.
- Sandbox internal FS tarred at retire -> /runs/<agent>/session/sandbox_fs.tar.gz
  (excl. caches/site-packages); sandbox auto-commits its /runs mount on terminate.
- gateway api() now mounts /runs rw + request access log into gateway_log.jsonl.

## 2025-12-05 20:25 PST — frontend refinements (spunky-plover)

- Main-agent session view now shows the agent's LIVE transcript: last ~40
  records of session/rpc.jsonl fetched through the existing hub run-file
  endpoint (/api/runs/<agent>/session/file?path=rpc.jsonl) — prompts/steers
  as "orchestrator ->", assistant text, tool calls/results, turn boundaries,
  provider switches. Refreshes each render (6s throttle).
- KIND_TEXT entries for `selection` (main-agent pick + reason + model) and
  `progress` (turn age/silence/activity) — were raw-JSON fallback before.
- Killswitch state tracked in derive(); mode label shows "KILLSWITCH ON".
- Redeployed zerosearch-frontend (v23) — verified live.

## 2025-12-05 21:00 PST — main-agent skill authoring (spunky-plover, BUILD ONLY)

woolly-gong spec (launch 9f85bef3 live — no deploys): main agent may emit a
`create_skill` decision during selection when a method proves out.

- orchestrator/skills_gen.py (new): generated-skill store at
  /runs/skills/generated/<name>/SKILL.md on zerosearch-runs (NOT baked into the
  image). _meta.json records {t,name,description,evidence,model} — caps survive
  orchestrator restarts: <=10 total, >=30min between creates. validate() enforces
  kebab name, no static-pool collision, >=100-char body, >=1 evidence exp_id.
- llm.py: PICK_PROMISING_PROMPT gains optional create_skill field
  {name,description,body,evidence}; max_tokens 4096->8192 so a full SKILL.md body
  doesn't truncate the JSON reply.
- core.py: _try_create_skill (validate -> write -> _commit_runs -> skill_created
  hub event, agent_id="orchestrator"); called once in _select_parent covering
  both Kimi and SubQ-failover picks. compose_spawn merges generated names into
  pick_skills (re-read every spawn). _install_tooling falls back SKILLS_DIR ->
  generated dir so volume-authored skills copy into the sandbox.
- ga.py: pick_skills(rng, plateaued, n, generated=None) — pool = static + generated.
- frontend app.js v24: KIND_TEXT skill_created + MSG_STYLE (violet spark).

Redeploy analysis sent to woolly-gong: run_orchestrator was started via
function.spawn() — an in-flight call keeps its old image; `modal deploy` does
NOT kill it but the feature can't activate mid-run either. Applies next launch.

Offline verified: validate/create/caps/rate-limit + pick_skills merge all pass.

## 2026-12-06 ~04:10Z — orchestrator resume/restart (spunky-plover), build-only

run.py start --resume <launch_id> restarts the orchestrator against a live
launch: rebuilds state from durable sources, adopts live sandboxes in place,
and takes a lease so the old call yields without killing agents. Verified
read-only against launch 9f85bef3: 12/12 agents reconstructed, 12/12 live
sandboxes matched, real --max-seconds (2700) recovered from live driver argv,
session=yes on all.

- resume.py (new): reconstruct() replays hub events (agent_spawned/finished/
  killed + promoted) + launch:<id> dict record + /runs/<launch>/agents.json
  snapshot -> seq, used_directions, seed_cursor, plateau, island_cycle, live/
  terminal agent split; _explicit flags always win over reconstructed values.
  _sandbox_index() lists pi-sandbox app sandboxes (app.app_id, sync generator)
  and probes each in ONE exec (zs.json + driver argv + session file) ->
  {sandbox_id, driver_max_seconds, session_path}. adopt_all() backfills
  meta["max_seconds"] from live driver argv (the real cap isn't stored in
  events/snapshot). Agents adopt: verify ZS_AGENT_ID, pkill stale driver/pi,
  re-copy driver.py+zs, relaunch driver with --session <path> (pi resumes
  the session JSONL under /root/.pi/agent/sessions/<cwd-slug>/ — nested
  layout, fixed SESSIONS_LS and _persist_session glob for */*.jsonl).
- core.py: lease via orchestrator_lease dict key ({token,call_id,t}) —
  checked on the 30s killswitch poll; superseded -> _superseded, exit loop,
  agents left running. _retire early-returns when superseded (no terminate,
  no agent_finished — agent isn't finished, new call owns it). Agent gains
  launch_id/session_id; ready record captures session_id. _persist_agents()
  -> save_snapshot() on spawn/ready/retire. adopt() prefers probed
  session_path, falls back to recorded session_id, then sessions-dir scan.
- run.py: --resume LAUNCH_ID; non-explicit flags nulled for remote
  reconstruction (_explicit map); --resume --dry-run runs
  resume_rebuild_local() — read-only against live hub + sandbox list.
- driver.py: --session flag already existed; adopt path is its consumer.

Rollout path for launch 9f85bef3 (woolly-gong's call): modal deploy
zerosearch-orchestrator (old call unaffected) -> run.py start --resume
9f85bef3... spawns new call -> new call takes lease, old yields on next poll
-> 12 sandboxes adopted in place, drivers relaunched on saved sessions.

## 2026-12-06 ~04:20Z — operator steer + Mapillary direction (spunky-plover), build-only

Operator steer: post `operator_steer` {target, message} events to the hub;
the orchestrator polls them on the 30s killswitch cadence and forwards
{"cmd":"steer","message":"[Operator] ..."} to matching running agents.
target = agent_id | "all" | island (0/1/2, "a0", "island:1"); payload.agent_id
accepted as the target field too. First poll seeds the cursor — steers posted
before orchestrator boot never replay. Forwarded steers do NOT count toward
MAX_NUDGES (operator input isn't an idle warning) but emit `nudge` events with
operator:true and land in rpc.jsonl as cmd records. `run.py steer --target X
--message Y` posts from any machine with the hub token. Verified: unit test
(targeting/dedup/no-replay) + a real operator_steer posted to the live hub
(returns in /events?kind=operator_steer — hub needs no whitelist change).
Frontend v28: operator_steer renders in feed; operator nudges show
"operator: <msg>".

Mapillary computed poses — sanctioned direction: briefs.py mapillary-computed
rewritten (allowed + promising, ~99% coverage evidence, three uses:
priors/scheduling, weak GT/debug, matching substitute; /data/mapillary_meta
offline cache — never the API, verify is network-blocked). PROMPT_TEMPLATE
gains a general data line + the "allowed / no-network / never the API" rule
for ALL agents. SEED_IDEAS.md: one mapillary seed appended per island (13-15
total; cursors at 4 -> next explore spawn per island draws a mapillary seed
post-resume) + "SANCTIONED and promising" note for the main agent.

## 2026-12-06 ~04:45Z — handoff race fix + zombie-supervise wedge fix (spunky-plover)

Incident: 04:20Z resume raced the old call — new call pkilled drivers before
old's next 30s lease poll; old's _retire terminated 7 sandboxes. Then the new
call wedged: supervise threads crashed on NotFoundError from proc.poll() on
the dead sandboxes -> 7 agents stuck state="running" (zombies) -> active=13>=12
-> backfill never fired -> population stalled at 6. agents.json also corrupted:
both calls raced the shared agents.tmp path (ENOENT on replace + torn file).

Fixes (all unit-tested):
- proc_running(): proc.poll() NotFoundError -> exited; used by watchdog,
  supervise exit, kill(), _yield_lease. Dead sandboxes now RETIRE instead of
  crashing the thread (the actual wedge).
- Two-phase handoff: new call waits for orchestrator_lease_ack:<launch> or
  90s timeout before touching any sandbox. Old call _yield_lease: _superseded
  FIRST, graceful {"cmd":"shutdown"} to drivers (they terminate pi), drain
  <=15s, THEN ack. _retire + _kill_agent re-check the lease on the spot —
  a driver exit during handoff is never treated as finished/killed.
- Lease is now PER-LAUNCH (orchestrator_lease:<launch_id>) — a foreign launch
  (throwaway test, parallel preflight) can no longer supersede the live run.
  Global orchestrator_lease is still written ONLY when superseding a
  same-launch holder (old-version calls watch only that key) and still read
  by _lease_lost with a launch_id match. ack likewise per-launch.
- budget_cap_usd written only on fresh launches — resume never clobbers it.
- agents.<lease_token>.tmp: unique tmp per call — no shared-tmp race.
- KILL_STALE: driver first (SIGTERM lets driver's own shutdown terminate pi),
  pi only if orphaned after.

Recovery: all 7 killed agents' pi sessions + rpc + sandbox_fs.tar.gz ARE
archived on /runs/<agent>/session/ (verified). The 5 adopted + a0-g0-013 are
live under the wedged call; a resume supersedes it via the global key, it
exits cleanly at its next poll, and adoption relaunches drivers on sessions.

## 2026-12-05 21:10 PST — mapillary_meta cache wrapped (buoyant-betta)

`/data/mapillary_meta/` on cityzero-sf is live with loader.py + README.md +
manifest.json (agents already confirmed reading it: cluster-shot poses decode,
100% coverage on their tiles).

Cached now: subset_meta 6,744/6,744 (dev+hidden tiles, image-keyed, no tile
labels), clusters 3,347, meshes 5,972 (~89% subset), detections 6,744,
img2shot 19,353 matches. Citywide `images/` is PARTIAL (188/512 shards ≈
211k recs) — the parallel run died on a local network drop; resumable via
`uv run --with modal modal run verifier/meta_cache.py --phase images` (+`--phase
repair` first for the 17 stale shards, +`map_features` for the SF landmark
grid). Verdicts + sample renders: zerosearch/DATA_SOURCES.md +
data_sources/*.png. Survey said: computed poses / clusters / detections worth
it; meshes marginal; map_features cheap; depth nonexistent.

## 2026-12-05 21:50 PST — systematic submissions + budget-rebase fix (spunky-plover)

Submissions are now the stated deliverable end-to-end: briefs.py PROMPT_TEMPLATE
"Your deliverable" section (out/cameras.json >=30% + splat + zs submit; an agent
with no submission is not finished). Watchdog deadline steers at 50% (build) and
80% (submit best run) of agent lifetime as nudge events (deadline:true), skipped
once a candidate_submitted lands (tracked via _refresh_submissions on the 30s
poll). Exploit no longer waits for verdicts: _evidence_candidates synthesizes
pickable lineages from submissions + ok experiments + findings; pick_promising
takes a submissions={submitted,not_submitted} block + the "pick from evidence
when no verdicts" rule. `run.py steer --target main` queues into _main_steer and
lands in the next selection prompt as operator notes. Dashboards: "Submitted"
stat card (app.js v30, TUI overview 6-card row), candidate_rejected in both feeds
(zs submit already posts it on rejection).

BUG FIX in adopt(): probed driver argv --max-seconds counts from the DRIVER's
launch, not the agent's spawn — subtracting full-since-spawn elapsed double-
counted and shrank adopted budgets to the 120s floor on 2nd+ resumes (likely
killed the 05:32Z adoptees ~2min in; backfill hid it). Now DRIVER_PROBE reads
the stale driver's etimes before KILL_STALE; remaining = argv - driver age.

NOTE: core.py intentionally left UNCOMMITTED — woolly-gong is merging his
supervisor.py hook (import supervisor, _last_spend_total, note_record,
maybe_review in the main loop) into the same working tree.
