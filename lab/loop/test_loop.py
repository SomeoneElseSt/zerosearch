#!/usr/bin/env python3
"""Check that loop.yaml parses and matches the contract.

Run: python3 lab/loop/test_loop.py
"""

from pathlib import Path
import sys

import yaml

LOOP_DIR = Path(__file__).resolve().parent
CONTRACT_STEP_IDS = [
    "orient",
    "hypothesis",
    "research",
    "look",
    "check_x",
    "diverge",
    "data",
    "reflect",
]
THRESHOLD = 0.5
MIN_CRITERIA = 2
MAX_CRITERIA = 4


def check(condition: bool, message: str) -> bool:
    if condition:
        return True
    print(f"FAIL: {message}")
    return False


def main() -> int:
    loop = yaml.safe_load((LOOP_DIR / "loop.yaml").read_text())
    ok = True
    ok &= check(isinstance(loop, dict), "loop.yaml is a mapping")
    ok &= check(loop.get("version") == 1, "version is 1")
    ok &= check(loop.get("threshold") == THRESHOLD, f"threshold is {THRESHOLD}")

    steps = loop.get("steps") or []
    ids = [step.get("id") for step in steps]
    ok &= check(ids == CONTRACT_STEP_IDS, f"step ids are exactly {CONTRACT_STEP_IDS}, got {ids}")

    for step in steps:
        step_id = step.get("id")
        ok &= check(bool((step.get("instructions") or "").strip()), f"{step_id}: has instructions")
        criteria = step.get("criteria") or {}
        ok &= check(
            MIN_CRITERIA <= len(criteria) <= MAX_CRITERIA,
            f"{step_id}: has {MIN_CRITERIA}-{MAX_CRITERIA} criteria, got {len(criteria)}",
        )
        for name, question in criteria.items():
            ok &= check(
                isinstance(question, str) and question.strip().endswith("?"),
                f"{step_id}.{name}: is a question",
            )
        for skill in step.get("skills") or []:
            ok &= check((LOOP_DIR / "skills" / skill / "SKILL.md").is_file(), f"{step_id}: skill {skill} exists")

    research = next((step for step in steps if step.get("id") == "research"), {})
    look = next((step for step in steps if step.get("id") == "look"), {})
    for step in (research, look):
        director = (step.get("role_overrides") or {}).get("director") or {}
        ok &= check(bool((director.get("instructions") or "").strip()),
                    f"{step.get('id')}: director has instructions")
        ok &= check(bool(director.get("criteria")), f"{step.get('id')}: director has criteria")

    gate = (loop.get("gates") or {}).get("experiment") or {}
    ok &= check(bool((gate.get("ready") or "").strip()), "gates.experiment.ready is set")

    if not ok:
        return 1
    print(f"OK: {len(steps)} steps, {sum(len(step.get('criteria') or {}) for step in steps)} criteria")
    return 0


if __name__ == "__main__":
    sys.exit(main())
