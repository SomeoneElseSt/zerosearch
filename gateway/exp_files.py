"""Staging of small experiment files uploaded with a gateway run request.

A running agent sandbox does not always see what it just wrote to /runs (the
volume mount lags), so `zs experiment run` sends the experiment's small text
files along with the request and the gateway writes them into
/runs/<agent_id>/<exp_id>/ itself before spawning the worker.

Pure helpers (no Modal): the API container imports this module, and the path
guards are unit-tested directly.
"""

from pathlib import Path

ALLOWED_SUFFIXES = (".py", ".json")
MAX_TOTAL_BYTES = 2 * 1024 * 1024
FORBIDDEN_PARTS = ("", ".", "..")


def valid_id(value: str) -> bool:
    return bool(value) and "/" not in value and "\\" not in value \
        and ".." not in value and not value.startswith(".")


def valid_rel_path(path: str) -> bool:
    """Relative, no traversal, allowed suffix only."""
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return False
    if any(part in FORBIDDEN_PARTS for part in path.split("/")):
        return False
    return Path(path).suffix in ALLOWED_SUFFIXES


def write_experiment_files(root: Path | str, agent_id: str, exp_id: str,
                           files, max_bytes: int = MAX_TOTAL_BYTES) -> list[str]:
    """Write {relpath: text} under <root>/<agent_id>/<exp_id>/.

    Returns the written relative paths. All-or-nothing: an invalid entry, a
    path escaping the experiment dir, or a total over max_bytes writes nothing
    (the caller then falls back to whatever is already on the volume).
    """
    if not isinstance(files, dict) or not files:
        return []
    if not valid_id(agent_id) or not valid_id(exp_id):
        return []
    base = (Path(root) / agent_id / exp_id).resolve()
    staged: list[tuple[Path, bytes]] = []
    total = 0
    for rel, content in files.items():
        if not valid_rel_path(rel) or not isinstance(content, str):
            return []
        data = content.encode()
        total += len(data)
        if total > max_bytes:
            return []
        target = (base / rel).resolve()
        if not target.is_relative_to(base) or target == base:
            return []
        staged.append((target, data))
    for target, data in staged:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return [str(target.relative_to(base)) for target, _ in staged]
