"""Generated skills: main-agent-authored skills persisted on the runs volume.

The main agent (selection LLM) may emit a `create_skill` decision when a method
proves out (passing verdict, beats_champion, strong reusable finding). Skills
land under /runs/skills/generated/<name>/SKILL.md — not baked into the image —
and join the injection pool for future spawns. Caps: MAX_GENERATED total,
MIN_INTERVAL_SECONDS between creations; state lives in _meta.json so limits
survive orchestrator restarts.
"""

import json
import re
import time
from pathlib import Path

GENERATED_ROOT = Path("/runs/skills/generated")
META_FILENAME = "_meta.json"
MAX_GENERATED = 10
MIN_INTERVAL_SECONDS = 30 * 60
MAX_NAME_LEN = 40
MAX_BODY_CHARS = 20_000
MAX_DESCRIPTION_CHARS = 200
MAX_EVIDENCE = 8
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){0,5}$")


def generated_dir(name: str, root: Path = GENERATED_ROOT) -> Path:
    return root / name


def generated_names(root: Path = GENERATED_ROOT) -> list[str]:
    """Names of generated skills with an on-disk SKILL.md, oldest first."""
    try:
        return sorted(
            d.name for d in root.iterdir()
            if d.is_dir() and (d / "SKILL.md").is_file())
    except OSError:
        return []


def _meta(root: Path) -> list[dict]:
    try:
        data = json.loads((root / META_FILENAME).read_text())
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def validate(request: object, taken: list[str],
             now: float, root: Path = GENERATED_ROOT) -> str | None:
    """Returns a rejection reason, or None when the request is creatable."""
    if not isinstance(request, dict):
        return "create_skill must be an object"
    name = str(request.get("name") or "").strip()
    if not KEBAB_RE.match(name) or len(name) > MAX_NAME_LEN:
        return f"invalid skill name {name!r} (kebab-case, <= {MAX_NAME_LEN} chars)"
    if name in taken or generated_dir(name, root).exists():
        return f"skill name {name!r} already exists"
    if not str(request.get("description") or "").strip():
        return "missing description"
    body = str(request.get("body") or "")
    if len(body.strip()) < 100:
        return "body too short to be a useful SKILL.md"
    if len(body) > MAX_BODY_CHARS:
        return f"body exceeds {MAX_BODY_CHARS} chars"
    evidence = request.get("evidence")
    if not isinstance(evidence, list) or not any(str(e).strip() for e in evidence):
        return "must cite at least one exp_id as evidence"
    entries = _meta(root)
    if len(entries) >= MAX_GENERATED:
        return f"generated-skill cap reached ({MAX_GENERATED})"
    if entries and now - float(entries[-1].get("t", 0)) < MIN_INTERVAL_SECONDS:
        wait = int(MIN_INTERVAL_SECONDS - (now - float(entries[-1].get("t", 0))))
        return f"rate limited: next skill in {wait}s"
    return None


def create(request: dict, model: str, root: Path = GENERATED_ROOT,
           now: float | None = None) -> dict:
    """Writes SKILL.md + meta entry. Call validate() first."""
    now = time.time() if now is None else now
    name = str(request["name"]).strip()
    skill_dir = generated_dir(name, root)
    skill_dir.mkdir(parents=True, exist_ok=True)
    body = str(request["body"]).strip() + "\n"
    (skill_dir / "SKILL.md").write_text(body)
    record = {
        "t": now, "name": name,
        "description": str(request["description"]).strip()[:MAX_DESCRIPTION_CHARS],
        "evidence": [str(e).strip() for e in request["evidence"] if str(e).strip()][:MAX_EVIDENCE],
        "model": model,
    }
    meta = _meta(root) + [record]
    (root / META_FILENAME).write_text(json.dumps(meta, indent=1) + "\n")
    return record
