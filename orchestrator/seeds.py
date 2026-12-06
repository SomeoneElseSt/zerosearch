"""Parse SEED_IDEAS.md: per-island gen-0 ideas + notes for the main agent."""

import re
from pathlib import Path

SEED_IDEAS_PATH = Path(__file__).resolve().parent / "SEED_IDEAS.md"
ISLAND_RE = re.compile(r"^##\s+Island\s+(\d+)", re.IGNORECASE)
NOTES_RE = re.compile(r"^##\s+Notes for the main agent", re.IGNORECASE)
IDEA_RE = re.compile(r"^\s*\d+\.\s+\*\*(.+?)\.\*\*\s*(.*)$")


def load(path: Path = SEED_IDEAS_PATH) -> tuple[dict[int, list[str]], str]:
    """Returns ({island: [idea text, ...]}, notes markdown)."""
    ideas: dict[int, list[str]] = {}
    notes_lines: list[str] = []
    island = None
    in_notes = False
    if not path.exists():
        path = SEED_IDEAS_PATH
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return ideas, ""
    for line in lines:
        m = ISLAND_RE.match(line)
        if m:
            island, in_notes = int(m.group(1)), False
            ideas.setdefault(island, [])
            continue
        if NOTES_RE.match(line):
            island, in_notes = None, True
            continue
        if in_notes:
            notes_lines.append(line)
            continue
        if island is None:
            continue
        idea = IDEA_RE.match(line)
        if idea:
            ideas[island].append(f"{idea.group(1)}. {idea.group(2)}".strip())
    return ideas, "\n".join(notes_lines).strip()


def next_idea(ideas: dict[int, list[str]], island: int, cursor: dict[int, int]) -> str | None:
    """Round-robin per island; None when the island's seeds are exhausted."""
    pool = ideas.get(island, [])
    idx = cursor.get(island, 0)
    if idx >= len(pool):
        return None
    cursor[island] = idx + 1
    return pool[idx]
