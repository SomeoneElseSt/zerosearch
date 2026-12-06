# frontend status

**Live:** https://stiven-martinez--zerosearch-frontend-web.us-east.modal.run
**Redeploy:** `cd frontend && uv run --with modal modal deploy app.py` (bump `?v=` in `index.html` when static assets change)

## What it is

A live view of the zerosearch run, rebuilt for a projector demo (v3).

1. **Lineage graph (hero)** - the population as an evolution tree, left to right by
   generation. Nodes are agents; edges are parent -> child, with crossover parents drawn
   as dashed violet edges. Node colour is state (running / passed / failed / killed /
   champion), size is the agent's best verifier rating, and skill pips sit under each node.
   Running GPU experiments pulse a ring coloured by GPU type; the champion's path from
   root to current best is highlighted in amber; new nodes fade/grow in.
2. **Lead curve** - "how many ideas the best one has beaten": a step line of the champion's
   matchup wins over time (plain words, not an Elo number), with promotion captions and a
   rug of pass/fail verdicts along the bottom.
3. **Counters** - agents running, GPUs in use /8, spent, experiments, verifier passes.
4. **Detail panel** - click a node (or a lineage link) for its idea, scoreboard, skills,
   lineage, verdicts, verifier renders and `method.md`.

Style: dark research instrument - IBM Plex Sans + Plex Mono (both self-hosted; the old
doubled `fonts/fonts/...` path is fixed), hairline rules, no card soup.

## Modes

| URL | What |
|---|---|
| `/` | live: polls the hub through the frontend's `/api/*` proxy (token injected server-side) |
| `/?demo` | replay `fixture.json` at 30x, loops (great before the real run) |
| `/?demo&speed=120` | faster replay (speed is a multiplier of real time) |
| `/?fixture` | the whole fixture shown at once |

If the hub is unreachable the live view falls back to the fixture.

## Fixture

`gen_fixture.py` generates `static/fixture.json` (stdlib only, seeded):
8 agents across 3 generations (3 seeds, 3 children, 2 crossovers), 51 GPU experiments
under the 8-GPU cap, 28 verdicts, 3 promotions, skill injections, a budget kill, GPU
decisions, and a rising champion staircase (1 -> 19 matchups won).

```bash
python3 gen_fixture.py   # rewrites static/fixture.json
```

## Notes

- `app.py` is unchanged: static assets at `/`, `/api/<path>` proxied to the hub with
  `X-Zerosearch-Token`. Deploy snapshots `static/`, so bump the `?v=` cache-buster.
- Tested in headless Chrome at 1920x1080 and 1280x720, in live, demo and fixture modes.
