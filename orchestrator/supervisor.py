"""Main-agent supervisor: every few minutes the main agent (Kimi, SubQ failover)
reviews the whole run and every live agent, then steers or kills where needed.

This is the loop a human operator was doing by hand: is anything stuck, is anyone
repeating a failing command, has anyone submitted, who needs a concrete fix.
Every review and action is logged to the hub (supervisor_review, nudge, agent_killed)
and the full prompt/response to orchestrator_llm.jsonl via llm.chat.
"""
from __future__ import annotations

import collections
import json
import re
import threading
import time

import llm

REVIEW_SECONDS = 5 * 60
RECENT_ACTIONS = 12            # per-agent tool calls kept in memory for the digest
COMMAND_CHARS = 220
RESULT_CHARS = 280
MIN_AGE_TO_KILL_SECONDS = 10 * 60
MAX_TOKENS = 6000

SUPERVISOR_PROMPT = """You are the main agent (research director) of zerosearch, supervising a
population of autonomous research agents on Modal. Goal of the run: turn unposed Mapillary
street photos of San Francisco into a Gaussian splat. Two stages: (1) camera poses for as many of
a tile's images as possible, (2) a splat trained from them. Mapillary's own computed poses are
ALLOWED (offline at /data/mapillary_meta; network is blocked at verify time).

Progress only counts through verifier submissions: an agent writes out/cameras.json
(>=30% of the tile's images, each {{qvec,tvec,fx,fy,cx,cy,w,h}} keyed by the tile index
filename) plus a trained splat, runs it through the gateway, then `zs submit --exp-id <id>`.
An agent without a submission is not finished. YOU are responsible for getting verified
candidates out of this population: diagnose and unblock agents yourself.

Every {minutes} minutes you get the run state and a digest of each live agent (direction,
time used, submissions, last tool calls and results). Decide, per agent:
- "steer": send a short, concrete message (what is wrong, the exact fix, what to do next).
  Use it for: repeating a failing command, chasing a dead end, ignoring the submission,
  missing a known working approach another agent already found, rejected submissions.
- "kill": only for an agent that is clearly stuck or looping with no progress (it frees the
  slot for a new agent). Never kill an agent younger than 10 minutes.
- "none": the agent is making progress; leave it alone. Do not micro-manage.
Point agents at each other's working results by agent id and path when useful.

Run state:
{run_state}

Live agents:
{agents}
{operator_notes}
Reply with ONE JSON object and nothing else:
{{"assessment": "<2-4 sentences on how the run is going and the biggest blocker>",
  "actions": [{{"agent_id": "<full id>", "action": "steer"|"kill"|"none",
               "message": "<for steer: the message to the agent>",
               "reason": "<one line, why>"}}]}}
Only list agents that need steer or kill."""


def _first_json(text: str) -> dict | None:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def note_record(agent, record: dict) -> None:
    """Called for every agent RPC record: keep a short rolling log of tool calls/results."""
    recent = getattr(agent, "recent_actions", None)
    if recent is None:
        recent = agent.recent_actions = collections.deque(maxlen=RECENT_ACTIONS)
    kind = record.get("type")
    if kind == "tool_execution_start":
        args = record.get("args") or {}
        command = args.get("command") or args.get("path") or json.dumps(args)[:COMMAND_CHARS]
        recent.append({"call": f"{record.get('toolName')}: {str(command)[:COMMAND_CHARS]}"})
        return
    if kind != "tool_execution_end":
        return
    content = (record.get("result") or {}).get("content") or []
    text = " ".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
    text = re.sub(r"\s+", " ", text).strip()
    if recent and "result" not in recent[-1]:
        recent[-1]["result"] = text[-RESULT_CHARS:]


class Supervisor:
    def __init__(self, orch):
        self.orch = orch
        self.last_review = time.time()  # first review one interval after start
        self.busy = False

    def maybe_review(self) -> None:
        if self.busy or time.time() - self.last_review < REVIEW_SECONDS:
            return
        self.last_review = time.time()
        self.busy = True
        threading.Thread(target=self._review_safely, daemon=True).start()

    def _review_safely(self) -> None:
        try:
            self._review()
        except Exception as error:
            self.orch.log(f"supervisor review failed: {error!r}")
        finally:
            self.busy = False

    # ---- digest ------------------------------------------------------

    def _run_state(self, live: list) -> dict:
        orch, hub = self.orch, self.orch.hub
        launch = f"{orch.launch_id}-"
        events = [e for e in hub.events(limit=0)
                  if (e.get("agent_id") or "").startswith(launch)]
        kinds = collections.Counter(e.get("kind") for e in events)
        finished = [e for e in events if e.get("kind") == "experiment_finished"]
        findings = [e for e in events if e.get("kind") == "finding"][-10:]
        rejections = [e for e in events if e.get("kind") == "candidate_rejected"][-8:]
        verdicts = [e for e in events if e.get("kind") == "verdict"][-6:]
        return {
            "minutes_since_launch": int((time.time() - orch.started_at) / 60),
            "hours_to_deadline": round((orch.deadline - time.time()) / 3600, 1),
            "spend_usd": getattr(orch, "_last_spend_total", None),
            "spend_cap_usd": orch.global_budget_cap,
            "live_agents": len(live),
            "agents_spawned_total": kinds["agent_spawned"],
            "experiments_ok": sum((e.get("payload") or {}).get("status") == "ok" for e in finished),
            "experiments_total": len(finished),
            "submissions": kinds["candidate_submitted"],
            "submitted_by": sorted(orch._submitted),
            "verdicts": [{"agent_id": e.get("agent_id"), **{k: (e.get("payload") or {}).get(k)
                          for k in ("exp_id", "pass", "beats_champion", "reason")}} for e in verdicts],
            "recent_rejected_submissions": [{"agent_id": e.get("agent_id"),
                                             **(e.get("payload") or {})} for e in rejections],
            "recent_findings": [{"agent_id": e.get("agent_id"),
                                 "title": str((e.get("payload") or {}).get("title") or "")[:160]}
                                for e in findings],
        }

    def _agent_digest(self, agent) -> dict:
        lifetime = getattr(agent, "lifetime_seconds", 0) or self.orch.agent_max_seconds
        recent = list(getattr(agent, "recent_actions", []) or [])
        calls = [a.get("call", "") for a in recent]
        repeated = [c for c, n in collections.Counter(calls).items() if n >= 3]
        return {
            "agent_id": agent.id,
            "island": agent.island,
            "direction": str((agent.direction or {}).get("title") or (agent.direction or {}).get("id") or ""),
            "minutes_used": int((time.time() - agent.started_at) / 60),
            "minutes_lifetime": int(lifetime / 60),
            "submitted": self.orch._submitted.get(agent.id, []),
            "turns": agent.turns,
            "silent_seconds": int(time.time() - agent.last_record_t),
            "repeated_commands": repeated,
            "recent_actions": recent,
        }

    # ---- review --------------------------------------------------------

    def _ask(self, prompt: str) -> tuple[dict | None, str]:
        orch = self.orch
        text = llm.chat(orch.orchestrator_model_id, "You supervise autonomous research agents.",
                        prompt, max_tokens=MAX_TOKENS, reasoning_effort="high",
                        on_attention=orch._attention)
        parsed = _first_json(text or "")
        if parsed is not None:
            return parsed, orch.orchestrator_model_id
        orch.log("supervisor: main-agent model failed or unparseable; failing over to SubQ")
        text = llm.chat(llm.SUBQ_MODEL_ID, "You supervise autonomous research agents.",
                        prompt, max_tokens=MAX_TOKENS, base_url=llm.SUBQ_URL,
                        on_attention=orch._attention)
        return _first_json(text or ""), llm.SUBQ_MODEL_ID

    def _review(self) -> None:
        orch = self.orch
        if orch._superseded:
            return
        live = [a for a in list(orch.agents.values()) if a.state == "running"]
        if not live:
            return
        notes = "\n".join(f"- {m}" for m in getattr(orch, "_main_steer", [])[-5:])
        prompt = SUPERVISOR_PROMPT.format(
            minutes=REVIEW_SECONDS // 60,
            run_state=json.dumps(self._run_state(live), separators=(",", ":")),
            agents=json.dumps([self._agent_digest(a) for a in live], separators=(",", ":")),
            operator_notes=f"\nOperator notes (follow these):\n{notes}\n" if notes else "")
        decision, model = self._ask(prompt)
        if decision is None:
            orch._attention("supervisor", "warn",
                "main-agent supervisor review failed (main model and SubQ)",
                "check orchestrator_llm.jsonl and the inference endpoints")
            return
        actions = [a for a in decision.get("actions") or [] if isinstance(a, dict)]
        done = [self._execute(a) for a in actions]
        assessment = str(decision.get("assessment") or "")[:1200]
        orch.log(f"supervisor review ({model}): {assessment[:300]} | actions={sum(done)}/{len(actions)}")
        orch.hub.event("supervisor_review", agent_id="orchestrator", payload={
            "assessment": assessment, "model": model, "live_agents": len(live),
            "actions": [{k: str(a.get(k) or "")[:400] for k in ("agent_id", "action", "reason", "message")}
                        for a in actions]})

    def _execute(self, action: dict) -> bool:
        orch = self.orch
        kind = str(action.get("action") or "").lower()
        agent = orch.agents.get(str(action.get("agent_id") or ""))
        if kind not in ("steer", "kill") or agent is None or agent.state != "running":
            return False
        reason = str(action.get("reason") or "")[:300]
        if kind == "kill":
            if time.time() - agent.started_at < MIN_AGE_TO_KILL_SECONDS:
                return False
            orch._kill_agent(agent, f"main agent: {reason}")
            return True
        message = str(action.get("message") or "").strip()
        if not message:
            return False
        agent.send({"cmd": "steer", "message": f"[Main agent] {message}"})
        orch.hub.event("nudge", agent_id=agent.id, payload={
            "by": "main_agent", "message": message[:600], "reason": reason})
        return True
