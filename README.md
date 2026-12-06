# zerosearch

A human-like autoresearch harness built on Modal, for turning 575,450 unposed street photos of San Francisco into a 3D reconstruction.

## Why

Agent swarms are good at climbing a hill you can score cheaply. Open research problems are not that: you need to read, check the literature, try an idea, look at what actually happened, find new data, and go round again. zerosearch runs that loop with a director agent and a population of researcher agents, all on Modal, with a verifier that decides what is actually better.

## How it works

The director keeps a portfolio of research directions and spawns researcher agents. Each researcher runs one experiment, looks at the output, checks the literature and the shared feed, writes a finding, and repeats. A hidden-tile verifier re-runs the best candidates itself and scores them with binary LLM vision judgements, so agents cannot promote their own claims.

Components:

- `orchestrator/` - the director: spawns agents, assigns tasks, injects skills, runs literature scouts and reviews, watches the deadline.
- `hub/` - single-writer event log, agent population, findings archive, budget and kill switch state.
- `gateway/` - the only way an agent gets a GPU. Grants, downgrades or queues requests and records cost.
- `verifier/` - re-runs a candidate on hidden tiles, applies code floors, renders a flythrough, judges it against the champion.
- `sandbox/` - runs one Pi agent inside a Modal Sandbox and copies its transcript out.
- `image/` - the shared GPU image (torch, gsplat, COLMAP, GLOMAP, VGGT, MASt3R).
- `frontend/` and `tui/` - live timeline and terminal view of the run.
- `skills/` - research skills injected into agents (contrarian, lit review, GPS-guided registration, and others).
- `lab/` - the newer research-loop harness: one persona, a `loop.yaml` cycle, task graph and findings board.

Mapped to Modal:

| Modal primitive | Used for |
|---|---|
| Model APIs | the agent model behind the director and researchers |
| Sandboxes | one CPU sandbox per agent, running Pi with the repo skills |
| GPU Functions | experiments, run only through the gateway, at most 8 GPUs at once |
| Volumes | the photo dataset, experiment outputs, hub state, model weights |

## Results so far

One overnight run on San Francisco:

- 71 agent sessions, 521 experiments, 116 findings.
- Classical SIFT matched about 4% of photo pairs of the same street taken years apart. SuperPoint + LightGlue matched 62%.
- 77% of photos at a test intersection were placed without GPS, with a median error of about 3 m.

## Repo layout

```
orchestrator/   director agent, portfolio, scouts, reviewers, local driver
hub/            event log and shared state service
gateway/        GPU broker and budget accounting
verifier/       hidden-tile replay, rendering, LLM vision judging
sandbox/        Pi-in-Sandbox runner and worker tools
image/          shared GPU image build and smoke tests
frontend/       ARTEX-style live web UI
tui/            terminal UI
skills/         research skills injected into agents
data_sources/   Mapillary source survey and verdicts
gpu/            GPU and storage probes
lab/            research-loop harness (loop.yaml, hub, feed, runner, gateway, web)
pitch/          hackathon pitch deck
transfer/       dataset transfer from cloud storage to Modal
chalk/          storage and concurrency benchmarks
```

## Running it

Requires the Modal CLI, Python 3.12, and `uv`. Run each command from the folder named in it.

Deploy the platform:

```bash
cd image && uv run modal run build.py            # build the shared GPU image, fetch weights
cd hub && uv run --with modal modal deploy app.py
cd gateway && uv run --with modal modal deploy app.py
cd verifier && uv run modal deploy app.py
cd frontend && uv run --with modal modal deploy app.py
```

Start the director:

```bash
cd orchestrator
uv run --with modal run.py ensure-infra          # runs volume and token secret
uv run --with modal run.py deploy
uv run --with modal run.py start \
  --hub-url <hub url> --gateway-url <gateway url> \
  --population 8 --deadline-epoch <unix ts>
uv run --with modal run.py start --resume <launch id>   # restart and adopt live sandboxes
```

Run the lab harness alongside it:

```bash
cd lab/hub && uv run --with modal modal deploy app.py
uv run --with modal modal deploy lab/feed/app.py
cd lab/gateway && uv run --with modal modal deploy app.py
uv run --with modal modal deploy lab/web/app.py
uv run --with modal lab/runner/launch.py deploy
uv run --with modal lab/runner/launch.py start --population 1 --hours 0.5 \
  --hub-url <zslab-hub url> --gateway-url <zslab-gateway url>
```

Modal secrets, by name only:

- `zerosearch-token` - shared auth header for hub, gateway, verifier and lab apps.
- `pi-modal-proxy-token` - Modal proxy token for the model endpoint.
- `subq-api` - SubQ API key, for the model and the Snap decision model.
- `perplexity-api` - literature search in agents and scouts.
- `kaggle-api` and `cityzero-azure` - only for the Kaggle bridge and dataset transfer.

## Pitch deck

`pitch/deck.html` (open in a browser) and `pitch/deck.pdf`.
