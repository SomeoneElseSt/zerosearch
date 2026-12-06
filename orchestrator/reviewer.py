"""Fresh-eyes reviewer: one LLM call over a launch's artifacts.

Runs every REVIEW_INTERVAL_SECONDS from the director loop. NOT a Pi agent and it
never sees the main agent's session: the input is main_notes.md, the launch's
findings/report titles (first ~400 chars each, newest last), and the running
agents with their spawn titles. The reply goes to main as a report-style
message and to the hub as a `review` event.

Auth is the same as verifier/judge.py: Modal's OpenAI-compatible inference
gateway, Authorization = MODAL_PROXY_TOKEN_ID.MODAL_PROXY_TOKEN_SECRET, model =
the endpoint hostname.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

from portfolio import UNKNOWN_FAMILY, normalize_family

INFERENCE_BASE = "https://inference.us-west.modal.direct/v1"
REVIEWER_MODEL_ID = "stiven-martinez--ep-zerosearch-orch-kimi-server.us-west.modal.direct"
REVIEW_INTERVAL_SECONDS = 30 * 60
# The first review of a process comes early: with frequent resumes the 30-min
# timer never fired (0 review events).
FIRST_REVIEW_SECONDS = 5 * 60
# ~60k tokens of input at a rough 4 chars/token.
REVIEW_INPUT_MAX_CHARS = 240_000
NOTES_MAX_CHARS = 30_000
DETAIL_CHARS = 400
MAX_TOKENS = 6000  # the reviewer endpoint reasons; reasoning eats tokens
TIMEOUT_S = 240
MAX_ATTEMPTS = 3
RETRY_DELAYS = (5, 20)
REVIEW_KINDS = ("finding", "report")

REVIEW_PROMPT = """You are a fresh-eyes research reviewer. Answer briefly: (1) what has the population converged on (approach families + share of agents); (2) has the key quality metric actually moved in the last 30-60 min, with numbers; (3) the most likely SHARED bottleneck that all variants hit; (4) 2-3 broadly different approach families not yet tried or abandoned too early, each with a one-line first experiment; (5) any result that looks like leakage or self-deception."""


def _auth() -> str:
    return (f"{os.environ['MODAL_PROXY_TOKEN_ID']}."
            f"{os.environ['MODAL_PROXY_TOKEN_SECRET']}")


def chat(system: str, user: str, max_tokens: int = MAX_TOKENS,
         model_id: str = REVIEWER_MODEL_ID, timeout: int = TIMEOUT_S,
         log=None, attempts: int = MAX_ATTEMPTS, reasoning_effort: str = "high") -> str | None:
    """One chat completion (same shape as the old supervisor's Kimi call).
    Returns the reply text, or None on any failure. Never raises."""
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "reasoning_effort": reasoning_effort,
    }
    payload = json.dumps(body).encode()
    try:
        headers = {"Authorization": f"Bearer {_auth()}", "Content-Type": "application/json"}
    except KeyError:
        if log:
            log("reviewer credentials unavailable")
        return None
    for attempt in range(attempts):
        request = urllib.request.Request(
            f"{INFERENCE_BASE}/chat/completions", data=payload,
            headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read())
            return (data["choices"][0]["message"]["content"] or "").strip() or None
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:200]
            if log:
                log(f"reviewer HTTP {error.code}: {detail}")
            if error.code not in (429, 500, 502, 503, 504):
                return None
        except Exception as error:
            if log:
                log(f"reviewer call failed: {type(error).__name__}: {error}")
        if attempt + 1 < attempts:
            time.sleep(RETRY_DELAYS[attempt])
    return None


def call_reviewer(input_text: str, model_id: str = REVIEWER_MODEL_ID,
                  timeout: int = TIMEOUT_S, log=None) -> str | None:
    return chat(REVIEW_PROMPT, f"# Run artifacts\n{input_text}", model_id=model_id,
                timeout=timeout, log=log)


def read_main_notes(launch_id: str, runs_dir: Path | str = "/runs") -> str:
    path = Path(runs_dir) / launch_id / "main_notes.md"
    try:
        return path.read_text(errors="replace")[:NOTES_MAX_CHARS]
    except OSError:
        return ""


def _detail(payload: dict) -> str:
    for field in ("title", "text", "summary"):
        if payload.get(field):
            return " ".join(str(payload[field]).split())[:DETAIL_CHARS]
    return json.dumps(payload, sort_keys=True)[:DETAIL_CHARS]


def collect_findings(hub, launch_id: str, max_chars: int = REVIEW_INPUT_MAX_CHARS,
                     detail_chars: int = DETAIL_CHARS) -> list[str]:
    """Findings + reports for this launch as lines, newest last, capped by chars
    (the newest are kept)."""
    prefix = f"{launch_id}-"
    events = []
    for kind in REVIEW_KINDS:
        for event in hub.events(kind=kind, limit=0):
            agent_id = str(event.get("agent_id") or "")
            if not agent_id.startswith(prefix):
                continue
            events.append((str(event.get("t") or ""), kind, agent_id,
                           event.get("payload") or {}))
    events.sort(key=lambda item: item[0])
    lines = []
    for stamp, kind, agent_id, payload in events:
        label = agent_id[len(prefix):]
        detail = _detail(payload)[:detail_chars]
        lines.append(f"- {stamp} [{kind}] {label}: {detail}")
    kept, total = [], 0
    for line in reversed(lines):
        if total + len(line) + 1 > max_chars:
            break
        kept.append(line)
        total += len(line) + 1
    return list(reversed(kept))


def build_review_input(launch_id: str, notes: str, findings: list[str],
                       running_agents: list[dict],
                       max_chars: int = REVIEW_INPUT_MAX_CHARS) -> str:
    """The reviewer's whole world: notes, running agents, findings. No session."""
    agents = "\n".join(
        f"- {a.get('id', '?')}: {a.get('title') or '(untitled)'}"
        for a in running_agents) or "(none running)"
    text = "\n\n".join([
        f"# main_notes.md ({launch_id})\n{notes or '(missing)'}",
        f"# running agents ({len(running_agents)})\n{agents}",
        f"# findings and reports (newest last, {len(findings)})\n" + ("\n".join(findings) or "(none)"),
    ])
    if len(text) <= max_chars:
        return text
    # Over the cap: keep the newest findings (they are at the end) and the notes head.
    marker = "\n\n[...truncated...]\n\n"
    head = max_chars // 6
    tail = max(0, max_chars - head - len(marker))
    return text[:head] + marker + text[-tail:]


def metric_trend(reply: str) -> str:
    """The reviewer's answer to (2) - one short line for the footer."""
    if not reply:
        return "n/a"
    import re

    match = re.search(r"\(?2[\).:]\s*(.+?)(?=\n\s*\(?3[\).:]|\Z)", reply, re.S)
    if not match:
        return "n/a"
    return " ".join(match.group(1).split())[:180]


def portfolio(running_agents: list[dict], max_chars: int = 200) -> str:
    """Short view of what the population is doing: family counts when titles
    repeat, else the running titles."""
    titles = [str(a.get("title") or a.get("id") or "?") for a in running_agents]
    if not titles:
        return "none"
    counts = Counter(titles)
    if any(n > 1 for n in counts.values()):
        parts = [f"{title} x{n}" if n > 1 else title for title, n in counts.items()]
    else:
        parts = titles
    text = ", ".join(parts)
    return text if len(text) <= max_chars else text[:max_chars - 1] + "…"


FAMILY_PROMPT = """Label each research direction by its underlying approach, grouping variants of the same approach. Use a short slug of lowercase letters, digits and dashes. Reuse an existing family whenever it fits and use the same slug for similar approaches in this batch. Return only a JSON object mapping each agent key to its family slug."""


def parse_families(reply: str, keys: list[str]) -> dict[str, str]:
    """JSON family map from a model reply; unknown/missing keys -> 'unknown'."""
    match = re.search(r"\{.*\}", str(reply or ""), re.S)
    data: dict = {}
    if match:
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            data = parsed
    return {key: normalize_family(data.get(key)) or UNKNOWN_FAMILY for key in keys}


def classify_families(items, existing=(), log=None) -> dict[str, str]:
    """One chat call: [(key, title, brief)] -> {key: family slug}. Never raises;
    a failed call labels everything 'unknown'."""
    keys = [key for key, _, _ in items]
    if not items:
        return {}
    user = json.dumps({
        "existing_families": list(existing),
        "agents": [{"key": key, "title": title, "brief": brief[:1500]}
                   for key, title, brief in items],
    }, indent=1)
    reply = chat(FAMILY_PROMPT, user, max_tokens=4096, timeout=30, log=log,
                 attempts=1, reasoning_effort="low")
    return parse_families(reply, keys)
