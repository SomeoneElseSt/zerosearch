"""Small-model calls from the orchestrator: goal checker + brief helpers (stdlib only).

Shared Model API endpoints 429 hard under concurrency (limits are per model per
workspace): every call retries with exponential backoff + jitter, and callers
should hold the per-model semaphore from `semaphore_for`.
"""

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

INFERENCE_URL = "https://inference.us-west.modal.direct/v1/chat/completions"
SUBQ_URL = "https://api.subq.ai/v1/chat/completions"
SUBQ_MODEL_ID = "subq-savant-latest"
REQUEST_TIMEOUT = 60
MAX_ATTEMPTS = 6
BASE_DELAY_SECONDS = 2.0
MAX_DELAY_SECONDS = 90.0
# In-flight LLM calls the orchestrator makes per model (agent-side calls are
# spread by assigning each agent a different endpoint, not capped here).
MAX_INFLIGHT_PER_MODEL = 4

_semaphores: dict[str, threading.Semaphore] = {}
_semaphores_lock = threading.Lock()

GOAL_CHECK_PROMPT = """You are the goal checker for an autonomous research agent in zerosearch.
The agent's goal: {goal}

The agent's latest response:
{text}

Recent tool activity: {activity}

Decide the goal state. Reply with ONLY one JSON object:
{{"status": "met" | "not_yet" | "impossible", "reason": "<one sentence>", "next": "<one-sentence suggestion for the agent's next step>"}}

- "met": the goal is satisfied or the agent has produced a submittable candidate (it ran zs submit, or produced splat.ply + cameras.json + method.md).
- "not_yet": work is in progress or blocked in a fixable way.
- "impossible": the direction cannot work / agent is stuck in a loop it cannot escape."""


def semaphore_for(model_id: str) -> threading.Semaphore:
    with _semaphores_lock:
        if model_id not in _semaphores:
            _semaphores[model_id] = threading.Semaphore(MAX_INFLIGHT_PER_MODEL)
        return _semaphores[model_id]


_LLM_LOG_PATH: str | None = None
_LLM_LOG_LOCK = threading.Lock()


def set_log_path(path: str) -> None:
    """Every orchestrator LLM call is appended here as JSONL (prompt, response,
    model, latency, token usage). Nothing in-process is the only copy."""
    global _LLM_LOG_PATH
    _LLM_LOG_PATH = path


def _log_call(entry: dict) -> None:
    if not _LLM_LOG_PATH:
        return
    try:
        import os
        os.makedirs(os.path.dirname(_LLM_LOG_PATH), exist_ok=True)
        with _LLM_LOG_LOCK, open(_LLM_LOG_PATH, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def chat(model_id: str, system: str, user: str, max_tokens: int = 512,
         on_429=None, on_attention=None, base_url: str = INFERENCE_URL,
         reasoning_effort: str | None = None) -> str | None:
    started = time.time()
    if base_url == SUBQ_URL:
        bearer = os.environ.get("SUBQ_API_KEY", "")
        if not bearer:
            _log_call({"t": started, "model": model_id, "base": SUBQ_URL,
                       "error": "no SUBQ_API_KEY"})
            return None
    else:
        token_id = os.environ.get("MODAL_PROXY_TOKEN_ID", "")
        token_secret = os.environ.get("MODAL_PROXY_TOKEN_SECRET", "")
        if not token_id:
            _log_call({"t": started, "model": model_id, "base": base_url,
                       "error": "no MODAL_PROXY_TOKEN_ID"})
            return None
        bearer = f"{token_id}.{token_secret}"
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    payload = json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {bearer}",
               "Content-Type": "application/json"}
    throttled, content, error_msg, usage = 0, None, "", None
    attempt = 0
    for attempt in range(MAX_ATTEMPTS):
        request = urllib.request.Request(base_url, data=payload, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                data = json.loads(response.read())
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage")
            break
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            error_msg = f"HTTP {error.code}: {detail[:200]}"
            if error.code in (401, 402, 403) or "credit" in detail.lower() \
                    or "quota" in detail.lower() and "exceed" in detail.lower():
                if on_attention:
                    on_attention(base_url.split("/")[2], "critical",
                                 f"{model_id} HTTP {error.code}: {detail[:200]}",
                                 "top up credits or fix auth for this provider")
                break
            if error.code not in (429, 500, 502, 503, 504):
                break
            throttled += 1
            if on_429 and error.code == 429:
                on_429(1, recovered=False)
        except Exception as error:
            error_msg = f"{type(error).__name__}: {error}"
            throttled += 1
        delay = min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * (2 ** attempt))
        time.sleep(delay * (0.5 + random.random()))
    if throttled and on_429:
        on_429(throttled, recovered=content is not None)
    _log_call({
        "t": started, "model": model_id, "base": base_url,
        "reasoning_effort": reasoning_effort, "system": system, "user": user,
        "response": content, "latency_ms": int((time.time() - started) * 1000),
        "usage": usage, "attempts": attempt + 1, "throttled": throttled,
        "error": error_msg or None})
    return content


PICK_PROMISING_PROMPT = """You are the research director of zerosearch, a population of agents
evolving methods for city-scale pose-free image reconstruction -> gaussian splats.

Recent agent findings (experiment summaries; newest last):
{findings}

Current candidates with verdicts (pass/fail from the verifier + Elo rating):
{candidates}

Submission state (candidate_submitted per agent — an agent with no submission
is NOT finished, weigh that when judging its line's maturity):
{submissions}

Pick the ONE experiment lineage most worth giving children to. Judge the MECHANISM
in the summaries — a failed verdict with a promising idea is still pickable; do not
just take the highest rating. When verdicts exist, prefer them; when none do, pick
from experiment results + findings (registered fraction, mechanism quality in the
summaries) — exploit starts before the first verdict. Reply with ONLY one JSON object:
{{"exp_id": "<exp id>", "agent_id": "<agent id>", "reason": "<one sentence>"}}
Reply {{"exp_id": null}} if nothing shown is worth building on.

Optionally, when the evidence shows a mechanism worth TEACHING — a passing verdict,
a beats_champion result, or a finding whose method clearly generalises — you may also
author a NEW skill that future agents will be injected with. Add one extra field:
{{"exp_id": ..., "agent_id": ..., "reason": ...,
  "create_skill": {{"name": "<kebab-case>", "description": "<one line>",
    "body": "<full SKILL.md markdown: what worked, key parameters, pointers to the
             winning code at /runs/<agent>/<exp>/run.py, caveats>",
    "evidence": ["<exp_id>", ...]}}}}
Rules for create_skill: at most one per reply; omit it (or null) whenever nothing
rises to that level — a skill is a strong claim that the method generalises. The
body must stand alone as instructions for an agent that has never seen the finding."""


def pick_promising(model_id: str, findings: list[dict], candidates: list[dict],
                   on_429=None, on_attention=None, base_url: str = INFERENCE_URL,
                   reasoning_effort: str | None = None,
                   extra_notes: str = "",
                   submissions: dict | None = None) -> dict | None:
    """Main agent selection: LLM reads recent summaries + verdicts, picks a parent.
    Returns None on call failure (caller fails over), {"exp_id": None} when the
    model says nothing is worth building on."""
    def dig(e: dict, fields: tuple) -> dict:
        return {k: e.get(k) for k in fields if e.get(k) is not None}

    findings_digest = [
        {**dig(e, ("t", "agent_id")), **dig(e.get("payload") or {},
             ("exp_id", "title", "summary"))}
        for e in findings[-30:]
    ]
    for f in findings_digest:
        f["summary"] = str(f.get("summary") or "")[:500]
        f["title"] = str(f.get("title") or "")[:120]
    candidates_digest = [
        dig(c, ("exp_id", "agent_id", "pass", "beats_champion", "rating", "title"))
        for c in candidates[:25]
    ]
    prompt = PICK_PROMISING_PROMPT.format(
        findings=json.dumps(findings_digest, separators=(",", ":")),
        candidates=json.dumps(candidates_digest, separators=(",", ":")),
        submissions=json.dumps(submissions or {}, separators=(",", ":")))
    if extra_notes:
        prompt += "\n\nStanding notes from the seed book:\n" + extra_notes
    sem = semaphore_for(model_id)
    with sem:
        raw = chat(model_id, "You reply with single JSON objects only.", prompt,
                   max_tokens=8192, on_429=on_429, on_attention=on_attention,
                   base_url=base_url, reasoning_effort=reasoning_effort)
    if not raw:
        return None
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        pick = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    return pick if isinstance(pick, dict) else None


def check_goal(model_id: str, goal: str, text: str, activity: str,
               on_429=None, on_attention=None) -> dict:
    sem = semaphore_for(model_id)
    with sem:
        raw = chat(model_id, "You reply with single JSON objects only.",
                   GOAL_CHECK_PROMPT.format(goal=goal, text=text[-6000:],
                                            activity=activity[-2000:]),
                   on_429=on_429, on_attention=on_attention)
    if not raw:
        return {"status": "not_yet", "reason": "goal checker unavailable", "next": "continue"}
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return {"status": "not_yet", "reason": f"unparseable: {raw[:100]}", "next": "continue"}
    try:
        verdict = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return {"status": "not_yet", "reason": f"unparseable: {raw[:100]}", "next": "continue"}
    if verdict.get("status") not in ("met", "not_yet", "impossible"):
        verdict["status"] = "not_yet"
    verdict.setdefault("reason", "")
    verdict.setdefault("next", "continue")
    return verdict
