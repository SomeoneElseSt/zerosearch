"""Genetic-algorithm selection: parents, novelty, annealing, plateau detection."""

import math
import random
import time

DEADLINE = "2026-12-06T11:00:00-08:00"
# Below this explore fraction the population fully exploits the leaderboard.
MIN_EXPLORE = 0.15
START_EXPLORE = 0.8
PLATEAU_SECONDS = 45 * 60
MIGRATION_PROB = 0.2

SKILL_POOL = [
    "orthogonal-ideas",
    "lit-review",
    "retrospective",
    "scale-test",
    "subsample-dashcam",
    "gps-guided-registration",
    "feedforward-poses",
    "old-ideas-remix",
]
CONTRARIAN = "contrarian"


def deadline_epoch() -> float:
    import datetime
    return datetime.datetime.fromisoformat(DEADLINE).timestamp()


def annealed_explore(now: float, started_at: float, end: float) -> float:
    if end <= started_at:
        return MIN_EXPLORE
    progress = min(1.0, max(0.0, (now - started_at) / (end - started_at)))
    return MIN_EXPLORE + (START_EXPLORE - MIN_EXPLORE) * (1.0 - progress)


def rating(candidate: dict) -> float:
    for key in ("rating", "elo", "score"):
        if key in candidate:
            return float(candidate[key])
    return 1.0 if candidate.get("pass") else 0.0


def pick_parent(leaderboard: list, island: int | None, rng: random.Random) -> dict | None:
    """Softmax over rating with a novelty bonus for underrepresented islands/agents."""
    candidates = [c for c in leaderboard if c.get("exp_id") or c.get("id")]
    if not candidates:
        return None
    same_island = [c for c in candidates if c.get("island") == island]
    pool = same_island if same_island and rng.random() > MIGRATION_PROB else candidates
    scores = [rating(c) for c in pool]
    best = max(scores) if scores else 0.0
    weights = [math.exp(s - best) for s in scores]  # stable softmax
    return rng.choices(pool, weights=weights, k=1)[0]


def pick_second_parent(leaderboard: list, first: dict, island: int | None,
                       rng: random.Random) -> dict | None:
    rest = [c for c in leaderboard if c is not first and (c.get("exp_id") or c.get("id"))]
    if not rest:
        return None
    same_island = [c for c in rest if c.get("island") == island]
    pool = same_island or rest
    return rng.choice(pool)


def pick_skills(rng: random.Random, plateaued: bool, n: int = 2,
                generated: list[str] | None = None) -> list[str]:
    pool = SKILL_POOL + [s for s in (generated or []) if s not in SKILL_POOL]
    skills = rng.sample(pool, k=min(n, len(pool)))
    if plateaued and CONTRARIAN not in skills:
        skills[0] = CONTRARIAN
    return skills


class PlateauTracker:
    """Detects when the best leaderboard rating stops improving."""

    def __init__(self):
        self.best = -math.inf
        self.best_since = time.time()

    def update(self, leaderboard: list) -> bool:
        """Returns True when the curve has plateaued for PLATEAU_SECONDS."""
        ratings = [rating(c) for c in leaderboard]
        top = max(ratings) if ratings else -math.inf
        if top > self.best:
            self.best = top
            self.best_since = time.time()
        return time.time() - self.best_since > PLATEAU_SECONDS
