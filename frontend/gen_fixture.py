"""Generate frontend/static/fixture.json - a plausible 2h zerosearch run in the ARCH.md event schema.

8 agents across 3 generations, ~50 GPU experiments, two crossovers, three
promotions and a rising "ideas beaten by the best" staircase, so `?demo`
replays a run that looks alive before the real one exists.

Run: python3 gen_fixture.py  (stdlib only)
"""
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

random.seed(7)
T0 = datetime(2026, 12, 6, 5, 30, 0, tzinfo=timezone.utc)  # 21:30 PST


def iso(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


events = []


def ev(t, agent_id, kind, parent_id=None, gpu_type=None, gpu_count=0, cost=0.0, **payload):
    events.append({
        "t": iso(t),
        "agent_id": agent_id,
        "parent_id": parent_id,
        "kind": kind,
        "gpu_type": gpu_type,
        "gpu_count": gpu_count,
        "cost_usd": round(cost, 4),
        "payload": payload,
    })


# ---------------------------------------------------------------- population
AGENTS = [
    # id, spawn minute, parents, mode, island, skills, idea title, idea text
    ("a0", 0.0, [], "seed", 0, ["lit-review"],
     "VGGT feed-forward poses",
     "Run VGGT once per tile shard for global camera init, skip the iterative mapper entirely. If the pointmaps are good enough, BA only needs to polish."),
    ("a1", 0.3, [], "seed", 0, ["orthogonal-ideas"],
     "GPS-bracketed expansion",
     "Seed registration at intersections, then always register the nearest high-inlier image inside 10/20/50 m brackets. Let GPS choose what to register next, not just scale."),
    ("a2", 0.7, [], "seed", 1, ["scale-test"],
     "MASt3R dense matching",
     "Replace SIFT pairs with MASt3R dense matching heads and build the pose graph directly, skipping two-view BA."),
    ("a3", 25.0, ["a0"], "child", 0, ["lit-review", "retrospective"],
     "VGGT init + overlap-window BA",
     "Keep a0's VGGT init but bundle-adjust only inside 40-image sliding windows over the overlap graph. Cheaper than global BA, and junctions anchor windows together."),
    ("a4", 33.0, ["a1"], "child", 0, ["orthogonal-ideas"],
     "Bracket order + dashcam subsampling",
     "Every 4th dashcam frame keeps the graph connected while cutting pairs ~60%; then run a1's bracket scheduler on the reduced graph."),
    ("a5", 41.0, ["a0", "a2"], "crossover", 1, ["scale-test"],
     "MASt3R features in GPS brackets",
     "Crossover of a0 and a2: a2's dense matcher produces the pairs, a0's forward pass initialises, and brackets order the registration."),
    ("a6", 63.0, ["a3"], "child", 0, ["retrospective"],
     "Junction merge of street mappers",
     "One mini-mapper per street, merged at intersections by shared-image anchoring. Directly attacks the 'parallel streets never connect' failure."),
    ("a7", 71.0, ["a1", "a3"], "crossover", 0, ["contrarian"],
     "Bracket scheduler x overlap BA",
     "Crossover of a1 and a3: bracket order picks the next image, overlap-window BA polishes it, junctions re-seed when the bracket closes."),
]

GEN = {}
for aid, _, parents, *_ in AGENTS:
    GEN[aid] = 0 if not parents else 1 + max(GEN[p] for p in parents)

for aid, t, parents, mode, island, skills, title, text in AGENTS:
    ev(t, aid, "agent_spawned", parent_id=(parents[0] if parents else None),
       island=island, skills=skills, mode=mode, parents=parents, gen=GEN[aid],
       reason={"seed": "initial population", "child": "exploit parent lineage",
               "crossover": "crossover of " + " x ".join(parents)}[mode])
    ev(t + 0.6, aid, "idea", title=title, text=text)

# ---------------------------------------------------------------- experiments
# (start, agent, gpu, duration, tile, ok)
GPU_RATE = {"L4": 0.74, "L40S": 1.99, "A100-80GB": 2.69, "H100": 4.29}
PLAN = [
    # generation 0 - exploring
    (4.0, "a0", "L4", 3.2, "tile-0142", True), (5.0, "a1", "L4", 3.5, "tile-0207", True),
    (6.0, "a2", "L40S", 5.0, "tile-0311", True), (12.0, "a0", "L4", 3.8, "tile-0143", True),
    (13.0, "a1", "L4", 4.0, "tile-0207", True), (15.0, "a2", "L40S", 5.0, "tile-0311", False),
    (22.0, "a0", "L40S", 5.0, "tile-0143", True), (26.0, "a1", "L40S", 5.5, "tile-0208", True),
    (28.0, "a2", "A100-80GB", 6.5, "tile-0312", True),
    # generation 1 - children of the leaders
    (27.0, "a3", "L4", 4.0, "tile-0143", True), (35.0, "a3", "L4", 4.0, "tile-0144", True),
    (35.0, "a4", "L4", 4.0, "tile-0207", True), (43.0, "a5", "L40S", 5.5, "tile-0311", True),
    (40.0, "a0", "L4", 4.0, "tile-0144", True), (44.0, "a3", "L40S", 5.5, "tile-0144", True),
    (45.0, "a1", "L4", 4.0, "tile-0209", False), (46.0, "a4", "L4", 4.0, "tile-0208", True),
    (48.0, "a2", "L4", 4.0, "tile-0312", True), (55.0, "a0", "L40S", 6.0, "tile-0145", True),
    (56.0, "a5", "L4", 4.0, "tile-0312", True), (58.0, "a3", "L4", 4.0, "tile-0145", True),
    (59.0, "a4", "L40S", 5.0, "tile-0209", True), (60.0, "a1", "L4", 4.0, "tile-0210", True),
    (66.0, "a2", "L4", 4.0, "tile-0313", False),
    # generation 2 - crossover + junction merge
    (65.0, "a6", "L4", 4.0, "tile-0145", True), (69.0, "a5", "L4", 4.0, "tile-0313", True),
    (72.0, "a3", "A100-80GB", 6.0, "tile-0146", True), (73.0, "a7", "L4", 4.0, "tile-0146", True),
    (74.0, "a4", "L4", 4.0, "tile-0210", True), (75.0, "a0", "L4", 4.0, "tile-0146", False),
    (78.0, "a6", "L40S", 5.5, "tile-0146", True), (82.0, "a1", "L40S", 5.0, "tile-0211", True),
    (84.0, "a7", "L4", 4.0, "tile-0147", True), (86.0, "a5", "L4", 4.0, "tile-0314", True),
    (88.0, "a2", "L4", 4.0, "tile-0313", False), (90.0, "a3", "L4", 4.0, "tile-0147", True),
    (92.0, "a4", "L4", 4.0, "tile-0211", True), (94.0, "a6", "L4", 4.0, "tile-0147", True),
    (95.0, "a0", "A100-80GB", 6.0, "tile-0147", True), (97.0, "a7", "L40S", 5.0, "tile-0148", True),
    (100.0, "a1", "L4", 4.0, "tile-0212", True), (102.0, "a5", "L4", 4.0, "tile-0315", True),
    (105.0, "a2", "L4", 4.0, "tile-0314", True), (106.0, "a6", "A100-80GB", 6.0, "tile-0148", True),
    (108.0, "a3", "L40S", 5.0, "tile-0148", True), (110.0, "a4", "L4", 4.0, "tile-0212", True),
    (112.0, "a7", "L4", 4.0, "tile-0149", True), (112.0, "a0", "L4", 4.0, "tile-0149", True),
    (114.0, "a1", "L4", 4.0, "tile-0213", True), (118.0, "a6", "L4", 4.0, "tile-0149", False),
    (119.0, "a3", "L4", 4.0, "tile-0150", True),
]

EXP = {}  # exp_id -> {agent, start, end, gpu, cost, ok}
counters = {}
for start, aid, gpu, dur, tile, ok in PLAN:
    n = counters.get(aid, 0) + 1
    counters[aid] = n
    eid = f"{aid}-e{n}"
    cost = GPU_RATE[gpu] * dur / 60
    EXP[eid] = {"agent": aid, "start": start, "end": start + dur, "gpu": gpu, "cost": cost, "ok": ok}
    ev(start, aid, "experiment_started", gpu_type=gpu, gpu_count=1, exp_id=eid, tiles=[tile])
    ev(start + dur, aid, "experiment_finished", gpu_type=gpu, gpu_count=1, cost=cost,
       exp_id=eid, tiles=[tile], status="ok" if ok else "failed",
       note="degenerate: all cameras collinear" if not ok else f"{gpu} run on {tile}")

# gpu decisions - the gateway granting / downgrading
for t, aid, req, got, reason in [
    (3.8, "a0", "L4", "L4", "proxy tile, small experiment"),
    (5.8, "a2", "L40S", "L40S", "mid-size: 512 images"),
    (27.8, "a2", "A100-80GB", "A100-80GB", "prior passing verdict, scale test"),
    (21.8, "a0", "A100-80GB", "L40S", "no passing verdict yet - downgraded"),
    (71.8, "a3", "A100-80GB", "A100-80GB", "scale test of a passing run"),
    (105.8, "a6", "A100-80GB", "A100-80GB", "district probe, prior pass"),
]:
    ev(t, aid, "gpu_decision", gpu_type=got, requested=req, granted=got, reason=reason)

# ---------------------------------------------------------------- verdicts
# (minute, exp_id, pass, beats_champion, rating)
VERDICTS = [
    (10.0, "a0-e1", True, True, 1524),     # first champion
    (11.0, "a2-e1", True, False, 1508),
    (18.0, "a1-e1", True, False, 1512),
    (21.0, "a0-e2", True, False, 1531),
    (24.0, "a2-e2", False, False, 1476),
    (33.0, "a0-e3", True, False, 1544),
    (38.0, "a1-e3", True, False, 1551),
    (40.0, "a1-e2", True, False, 1547),
    (42.0, "a2-e3", False, False, 1461),
    (50.0, "a3-e1", True, False, 1549),
    (52.0, "a3-e2", False, False, 1502),
    (54.0, "a4-e2", False, False, 1489),
    (57.0, "a5-e1", True, False, 1538),
    (61.0, "a3-e3", True, True, 1602),     # champion change
    (64.0, "a0-e4", False, False, 1519),
    (70.0, "a5-e3", True, False, 1587),
    (76.0, "a3-e5", True, False, 1618),
    (80.0, "a4-e4", False, False, 1504),
    (86.0, "a5-e4", True, False, 1594),
    (88.0, "a7-e2", True, False, 1609),
    (92.0, "a2-e5", False, False, 1470),
    (97.0, "a6-e3", True, True, 1668),     # champion change
    (101.0, "a1-e7", True, False, 1612),
    (104.0, "a5-e4", False, False, 1553),
    (108.0, "a4-e5", True, False, 1601),
    (110.0, "a2-e7", False, False, 1452),
    (113.0, "a7-e4", True, False, 1637),
    (116.0, "a0-e7", True, False, 1588),
]

for t, eid, ok, beats, rating in VERDICTS:
    aid = EXP[eid]["agent"]
    ev(EXP[eid]["end"] + 1.0, aid, "candidate_submitted", exp_id=eid, tile="tile-0142")
    ev(t, aid, "verdict", exp_id=eid, **{"pass": ok, "beats_champion": beats, "rating": rating})

# ---------------------------------------------------------------- promotions
PROMOS = [
    (10.6, "a0", "a0-e1", 1524, "tile", "first idea to pass the verifier"),
    (61.6, "a3", "a3-e3", 1602, "tile", "overlap-window BA takes the lead"),
    (97.6, "a6", "a6-e3", 1668, "neighbourhood", "junction merge wins on 3 tiles"),
]
for t, aid, eid, rating, level, caption in PROMOS:
    ev(t, aid, "promoted", exp_id=eid, rating=rating, level=level, caption=caption)

# ---------------------------------------------------------------- mutations, kills, notes
for t, aid, skill, reason in [
    (31.0, "a3", "contrarian", "lineage plateau - try the opposite"),
    (68.0, "a6", "scale-test", "promote winner to neighbourhood"),
    (90.0, "a4", "retrospective", "repeated degenerate mappers"),
    (103.0, "a7", "orthogonal-ideas", "island diversity"),
]:
    ev(t, aid, "skill_injected", skill=skill, reason=reason)

for t, aid, text in [
    (16.0, "a3", "every-4th dashcam frame keeps connectivity, cuts pairs 60%"),
    (47.0, "a4", "junction merge removes the 'parallel streets' failure entirely"),
    (63.5, "a6", "per-street mappers connect at intersections in 8/10 cases"),
    (81.0, "a7", "bracket order + overlap BA: 91% registered on tile-0146"),
    (99.0, "a1", "inlier filter kills the banner/watermark false matches"),
]:
    ev(t, aid, "finding", text=text)

for t, aid, reason in [
    (29.0, "a2", "no output for 5 min", ),
    (49.0, "a0", "stall in BA loop"),
    (85.0, "a5", "repeating the same tile"),
]:
    ev(t, aid, "nudge", reason=reason, from_="watchdog")

ev(104.0, "a5", "budget_exceeded", spent=30.2, cap=30)
ev(104.2, "a5", "agent_killed", reason="budget exceeded", spent=30.2)
ev(120.0, "a2", "agent_finished", reason="island-1 quota reached", spent=11.4)

# one experiment still running when the replay ends
ev(121.0, "a7", "experiment_started", gpu_type="H100", gpu_count=1, exp_id="a7-e5",
   tiles=["tile-0149", "tile-0150"])

ev(21.0, "spend-watcher", "attention", source="spend-watcher", severity="warn",
   message="Research budget reached 80%.", fix="Review planned GPU runs before starting new experiments.")
ev(76.0, "subq", "attention", source="subq", severity="critical",
   message="SubQ credits are exhausted.", fix="Top up SubQ credits or switch the affected agents to Modal Model API.")

events.sort(key=lambda e: e["t"])

# ---------------------------------------------------------------- side-panel data
METHODS = {
    "a6-e3": "# junction merge of street mappers\n\nOne mini-mapper per street, each seeded at an intersection and\nkept inside its own street's images. Junction windows merge\nsub-maps by shared-image anchoring, so parallel streets can\nnever stay disconnected.\n\n- 3 tiles / 1,180 imgs, 4 min on L4\n- registered 91% of tile images\n- champion since t+97m",
    "a3-e3": "# VGGT init + overlap-window BA\n\nVGGT gives a global init in one pass; bundle adjustment runs\nonly inside 40-image sliding windows over the overlap graph.\nJunction windows tie the windows together.\n\n- tile-0144, 5.5 min on L40S\n- 88% registered, no floaters",
    "a1-e3": "# GPS-bracketed expansion\n\nSeed at intersections, register nearest-high-inlier next inside\n10/20/50 m brackets. GPS chooses *what to register*, not just\nthe scale.\n\n- tile-0208, 5.5 min on L40S",
    "a5-e1": "# MASt3R features + bracket order\n\nDense MASt3R matches replace SIFT pairs, brackets order the\nregistration. Crossover of a0 and a2.\n\n- tile-0311, 5.5 min on L40S",
}

LEADERBOARD = [
    {"agent_id": "a6", "exp_id": "a6-e3", "rating": 1668, "pass": True, "beats_champion": True,
     "tiles": ["tile-0147"], "method_md": METHODS["a6-e3"],
     "thumbnails": ["thumbs/render-1.svg", "thumbs/render-2.svg"]},
    {"agent_id": "a3", "exp_id": "a3-e3", "rating": 1602, "pass": True, "beats_champion": False,
     "tiles": ["tile-0144"], "method_md": METHODS["a3-e3"],
     "thumbnails": ["thumbs/render-3.svg"]},
    {"agent_id": "a1", "exp_id": "a1-e3", "rating": 1551, "pass": True, "beats_champion": False,
     "tiles": ["tile-0208"], "method_md": METHODS["a1-e3"],
     "thumbnails": ["thumbs/render-4.svg"]},
    {"agent_id": "a5", "exp_id": "a5-e1", "rating": 1538, "pass": True, "beats_champion": False,
     "tiles": ["tile-0311"], "method_md": METHODS["a5-e1"], "thumbnails": []},
]

agent_rows = []
for aid, t, parents, mode, island, skills, title, text in AGENTS:
    mine = [e for e in events if e["agent_id"] == aid]
    injected = [e["payload"]["skill"] for e in mine if e["kind"] == "skill_injected"]
    verdicts = [e["payload"] for e in mine if e["kind"] == "verdict"]
    best = max([v.get("rating") or 0 for v in verdicts], default=0)
    agent_rows.append({
        "agent_id": aid, "parent_id": parents[0] if parents else None, "parents": parents,
        "island": island, "skills": skills + injected,
        "status": "killed" if aid == "a5" else ("finished" if aid == "a2" else "running"),
        "spent": round(sum(e["cost_usd"] for e in mine), 3),
        "experiments": sum(1 for e in mine if e["kind"] == "experiment_finished"),
        "best_verdict": {"pass": any(v["pass"] for v in verdicts), "rating": best},
    })

out = {"events": events, "agents": agent_rows, "leaderboard": LEADERBOARD,
       "note": "fixture - mirrors ARCH.md schema; real data comes from hub /events /agents /leaderboard"}
Path(__file__).parent.joinpath("static/fixture.json").write_text(json.dumps(out, indent=1))
print(f"wrote {len(events)} events, {len(agent_rows)} agents, {len(LEADERBOARD)} candidates, "
      f"{len(EXP)} experiments")
