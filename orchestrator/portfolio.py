"""Deterministic family shares for sub-agents active in the last hour."""

import re

WINDOW_SECONDS = 3600
TARGET_SHARE = 0.5
UNKNOWN_FAMILY = "unknown"
MAX_FAMILY_CHARS = 32


def normalize_family(value) -> str:
    """A family slug: lowercase letters, digits and dashes."""
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return cleaned[:MAX_FAMILY_CHARS].rstrip("-")


def window_families(seen: dict[str, tuple[str, float]], now: float) -> dict[str, str]:
    """agent_id -> (family, last time it was running): keep the last-hour window."""
    return {agent_id: family for agent_id, (family, stamp) in seen.items()
            if now - WINDOW_SECONDS <= stamp <= now}


def counts_by_family(families) -> dict[str, int]:
    counts: dict[str, int] = {}
    for family in families:
        name = family or UNKNOWN_FAMILY
        counts[name] = counts.get(name, 0) + 1
    return counts


def share(counts: dict[str, int], family: str) -> float:
    total = sum(counts.values())
    return counts.get(family, 0) / total if total else 0.0


def over_target(counts: dict[str, int]) -> str | None:
    return next((family for family in counts if share(counts, family) > TARGET_SHARE), None)


def footer_line(counts: dict[str, int]) -> str:
    """'Portfolio (last 60 min): 3dgs-splat 7/12 (58%) > 50% target | ibr 2 | ...'"""
    total = sum(counts.values())
    if not total:
        return "Portfolio (last 60 min): none"
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    name, count = ordered[0]
    percent = count / total
    head = f"{name} {count}/{total} ({percent:.0%})"
    if percent > TARGET_SHARE:
        head += f" > {TARGET_SHARE:.0%} target"
    parts = [head] + [f"{name} {count}" for name, count in ordered[1:]]
    return "Portfolio (last 60 min): " + " | ".join(parts)
