"""Resume support: rebuild orchestrator state from durable sources, adopt sandboxes.

`run.py start --resume <launch_id>` restarts the population loop on the SAME
launch id. State is rebuilt from hub events + the zerosearch-hub-state Dict +
/runs/<launch>/agents.json (written by this code on every spawn/adopt/retire).
Live agent sandboxes are re-adopted: identity via /etc/zs.json, stale procs
cleared, driver.py re-launched with `pi --session <path>` so the agent resumes
its session with full history.
"""

import json
import os
import re
import time
from pathlib import Path

import modal

import briefs  # noqa: E402  (orchestrator dir is already on sys.path)
import ga  # noqa: E402
import pi_sandbox  # noqa: E402  (sandbox dir added by core.py)

RUNS_DIR = Path("/runs")
STATE_DICT_NAME = "zerosearch-hub-state"
AGENTS_SNAPSHOT = "agents.json"
AGENT_SEQ_RE = re.compile(r"-(\d{3})$")
SEED_SUFFIX = "+seed"
POP_RE = re.compile(r"pop=(\d+)\s+islands=(\d+)")
SESSIONS_LS = ("ls -t /root/.pi/agent/sessions/*/*.jsonl "
               "/root/.pi/agent/sessions/*.jsonl 2>/dev/null | head -1")
# Kill the driver FIRST (SIGTERM; its own shutdown path terminates pi), give
# pi a moment to drain, then clean whatever remains. In the happy path the
# prior orchestrator already shut these down via the shutdown cmd.
KILL_STALE = ("pkill -f 'driv[e]r\\.py' 2>/dev/null; sleep 3; "
              "pkill -9 -f 'driv[e]r\\.py' 2>/dev/null; "
              "pkill -f '[p]i-coding-agent' 2>/dev/null; sleep 1; "
              "pgrep -fa 'driv[e]r|[p]i-coding-agent' || true")
# One exec -> identity config + live driver's argv (true --max-seconds) + session file.
PROBE_CMD = ("cat /etc/zs.json 2>/dev/null; echo @@@; "
             "pgrep -af 'driv[e]r' 2>/dev/null | head -3; echo @@@; " + SESSIONS_LS)
# Budget rebase: the stale driver's argv --max-seconds counts from ITS launch,
# not the agent's spawn — remaining = argv - driver age (etimes).
DRIVER_PROBE = ("ps -eo etimes=,args= 2>/dev/null | "
                "grep 'driv[e]r\\.py' | head -1")
DRIVER_PROBE_RE = re.compile(r"^\s*(\d+)\s+.*?--max-seconds\s+(\d+)")

RESUME_PROMPT = (
    "The orchestrator restarted mid-run. Your session history and all files are "
    "intact. Continue your work toward your goal from where you left off — do "
    "not restart the direction. Reply with a one-line status, then keep going."
)


def _parse_t(value) -> float | None:
    """Event timestamps are ISO strings; meta timestamps are already floats."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return time.mktime(time.strptime(str(value), "%Y-%m-%dT%H:%M:%S.%fZ"))
    except (ValueError, TypeError):
        try:
            return time.mktime(time.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ"))
        except (ValueError, TypeError):
            return None


def direction_for_resume(dir_id: str) -> dict:
    """Rebuild a full direction dict from the id stored on agent_spawned events."""
    base = dir_id[:-len(SEED_SUFFIX)] if dir_id.endswith(SEED_SUFFIX) else dir_id
    for d in briefs.DIRECTIONS:
        if d["id"] == base:
            return {"id": dir_id, "title": d["title"], "brief": d["brief"]}
    if dir_id.startswith("exploit-"):
        return {"id": dir_id, "title": f"Improve on {dir_id[len('exploit-'):]}",
                "brief": ("A parent lineage was picked as promising. Extend its "
                          "mechanism; do not re-run it unchanged.")}
    return {"id": dir_id or "resumed", "title": dir_id or "resumed",
            "brief": f"Continue the resumed line of research ({dir_id or 'unknown'})."}


# --------------------------------------------------------------- snapshot ----

def snapshot_path(orch) -> Path:
    return RUNS_DIR / orch.launch_id / AGENTS_SNAPSHOT


def save_snapshot(orch) -> None:
    """/runs/<launch>/agents.json — everything a resume needs to rebuild."""
    try:
        path = snapshot_path(orch)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "launch_id": orch.launch_id, "saved_at": time.time(),
            "seq": orch.seq, "seed_cursor": orch.seed_cursor,
            "used_directions": sorted(orch.used_directions),
            "started_at": orch.started_at,
            # Main-agent commands / reports already handled: a resumed process
            # must never execute them twice (spawn floods, duplicate replies).
            "dedupe": orch.dedupe_state() if hasattr(orch, "dedupe_state") else {},
            "config": {
                "population": orch.population_size, "islands": orch.n_islands,
                "model_ids": orch.model_ids, "checker_model_id": orch.checker_model_id,
                "orchestrator_model_id": orch.orchestrator_model_id,
                "budget_cap": orch.budget_cap,
                "global_budget_cap": orch.global_budget_cap,
                "agent_max_seconds": orch.agent_max_seconds,
                "deadline_epoch": orch.deadline,
            },
            "agents": {
                a.id: {
                    "island": a.island, "generation": a.generation,
                    "parent_id": a.parent_id, "skills": a.skills,
                    "model_id": a.model_id, "sandbox_id": a.sandbox_id,
                    "session_id": a.session_id, "state": a.state,
                    "started_at": a.started_at, "max_seconds": a.max_seconds,
                    "direction_id": (a.direction or {}).get("id", ""),
                    "turns": a.turns, "nudges": a.nudges,
                }
                for a in orch.agents.values()
            },
        }
        # Unique tmp per call: two orchestrators sharing agents.tmp raced and
        # tore agents.json + ENOENT'd the replace (04:20Z incident).
        tmp = path.with_name(f"agents.{orch.lease_token or 'x'}.tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, path)
        orch._commit_runs()
    except Exception as error:
        orch.log(f"agents snapshot save failed: {error}")


def _load_snapshot(orch) -> dict:
    try:
        return json.loads(snapshot_path(orch).read_text())
    except (OSError, json.JSONDecodeError):
        return {}


# ----------------------------------------------------------- reconstruction --

def reconstruct(orch) -> str:
    """Fill orch's derived state from durable sources. Returns a summary string."""
    lid = orch.launch_id
    prefix = f"{lid}-"
    explicit = getattr(orch, "_explicit", {})
    snap = _load_snapshot(orch)
    snap_cfg = snap.get("config") or {}
    snap_agents = snap.get("agents") or {}

    events = orch.hub.events(limit=0)
    spawned: dict[str, dict] = {}
    first_t, last_promoted_t = None, None
    for ev in sorted(events, key=lambda e: str(e.get("t") or "")):
        t = _parse_t(ev.get("t"))
        if t and (first_t is None or t < first_t):
            first_t = t
        if ev.get("kind") == "promoted" and t:
            last_promoted_t = t
        aid = str(ev.get("agent_id") or "")
        if not aid.startswith(prefix):
            continue
        kind, p = ev.get("kind"), ev.get("payload") or {}
        if kind == "agent_spawned":
            m = AGENT_SEQ_RE.search(aid)
            if m:
                orch.seq = max(orch.seq, int(m.group(1)))
            spawned[aid] = {
                "id": aid, "island": int(p.get("island", 0)),
                "generation": int(p.get("generation", 0)),
                "direction_id": str(p.get("direction") or ""),
                "skills": p.get("skills") or [],
                "model_id": str(p.get("model") or ""),
                "parent_id": ev.get("parent_id"),
                "started_at": t or time.time(),
                "max_seconds": orch.agent_max_seconds,
                "sandbox_id": "", "session_id": "",
                "state": "running", "turns": 0, "nudges": 0,
            }
            if p.get("direction"):
                orch.used_directions.add(p["direction"])
            if str(p.get("direction", "")).endswith(SEED_SUFFIX):
                isl = int(p.get("island", 0))
                orch.seed_cursor[isl] = orch.seed_cursor.get(isl, 0) + 1
        elif kind in ("agent_finished", "agent_killed") and aid in spawned:
            spawned[aid]["state"] = "terminal"

    # Snapshot wins for per-agent liveness data (sandbox/session ids, turns).
    for aid, meta in snap_agents.items():
        if aid in spawned:
            spawned[aid].update({k: meta.get(k) for k in
                                 ("sandbox_id", "session_id", "turns", "nudges",
                                  "started_at", "max_seconds")
                                 if meta.get(k) not in (None, "")})
            if meta.get("state") in ("done", "killed", "error", "stopped"):
                spawned[aid]["state"] = "terminal"
            elif meta.get("state") == "paused":
                # Paused agents are still alive and waiting for a decision: adopt
                # them without prompting, and keep them paused.
                spawned[aid]["state"] = "paused"

    # Config: snapshot > hub launch record > log parse > events inference.
    try:
        st = modal.Dict.from_name(STATE_DICT_NAME)
        launch_rec = st.get(f"launch:{lid}") or {}
        cap_usd = st.get("budget_cap_usd")
    except Exception:
        launch_rec, cap_usd = {}, None
    pop_islands = _pop_islands_from_log(orch)
    if not explicit.get("population"):
        orch.population_size = int(snap_cfg.get("population")
                                   or (pop_islands or (0, 0))[0] or len(spawned) or 2)
    if not explicit.get("islands"):
        orch.n_islands = int(snap_cfg.get("islands")
                             or (pop_islands or (0, 0))[1]
                             or (max(m["island"] for m in spawned.values()) + 1
                                 if spawned else 1))
    if not explicit.get("deadline_epoch"):
        orch.deadline = float(launch_rec.get("deadline") or orch.deadline)
    if not explicit.get("budget_cap"):
        orch.budget_cap = float(cap_usd or snap_cfg.get("budget_cap") or orch.budget_cap)
    if not explicit.get("global_budget_cap"):
        orch.global_budget_cap = float(launch_rec.get("global_budget_cap")
                                       or snap_cfg.get("global_budget_cap")
                                       or orch.global_budget_cap)
    if not explicit.get("agent_max_seconds"):
        orch.agent_max_seconds = int(
            snap_cfg.get("agent_max_seconds") or orch.agent_max_seconds)
    if not explicit.get("model_ids"):
        seen, ids = set(), []
        for ev in events:
            aid = str(ev.get("agent_id") or "")
            if ev.get("kind") == "agent_spawned" and aid.startswith(prefix):
                mid = str((ev.get("payload") or {}).get("model") or "")
                if mid and mid not in seen:
                    seen.add(mid)
                    ids.append(mid)
        orch.model_ids = snap_cfg.get("model_ids") or ids or orch.model_ids
    if not explicit.get("checker_model_id"):
        orch.checker_model_id = (snap_cfg.get("checker_model_id")
                                 or orch.model_ids[0] if orch.model_ids
                                 else orch.checker_model_id)
    if not explicit.get("orchestrator_model_id"):
        orch.orchestrator_model_id = (snap_cfg.get("orchestrator_model_id")
                                      or _orch_model_from_events(events)
                                      or orch.orchestrator_model_id)

    orch.started_at = float(snap.get("started_at") or first_t or orch.started_at)
    for sid_dir in snap.get("used_directions") or []:
        orch.used_directions.add(sid_dir)
    for k, v in (snap.get("seed_cursor") or {}).items():
        orch.seed_cursor[int(k)] = max(orch.seed_cursor.get(int(k), 0), int(v))
    if snap.get("seq"):
        orch.seq = max(orch.seq, int(snap["seq"]))
    orch._island_cycle = len(spawned)

    # Plateau state from leaderboard + last promotion.
    ratings = []
    try:
        ratings = [ga.rating(c) for c in orch.hub.leaderboard()]
    except Exception:
        pass
    orch.plateau.best = max(ratings) if ratings else float("-inf")
    orch.plateau.best_since = last_promoted_t or orch.started_at

    live = [m for m in spawned.values() if m["state"] in ("running", "paused")]
    for m in live:
        m["direction"] = direction_for_resume(m["direction_id"])
    orch._resume_live = live
    orch._resume_terminal = [m for m in spawned.values() if m["state"] != "running"]

    srcs = []
    if snap:
        srcs.append("agents.json")
    srcs.append(f"{len(events)} events")
    if launch_rec:
        srcs.append("launch record")
    return (
        f"resume {lid}: {len(spawned)} agents ({len(live)} live, "
        f"{len(orch._resume_terminal)} terminal), islands={orch.n_islands} "
        f"pop={orch.population_size} seq={orch.seq} dirs={len(orch.used_directions)} "
        f"seed_cursor={orch.seed_cursor} started={time.strftime('%H:%MZ', time.gmtime(orch.started_at))} "
        f"deadline={time.strftime('%H:%MZ', time.gmtime(orch.deadline))} "
        f"caps=${orch.budget_cap:.0f}/${orch.global_budget_cap:.0f} "
        f"models={len(orch.model_ids)} sources=[{', '.join(srcs)}]"
    )


def _pop_islands_from_log(orch) -> tuple[int, int] | None:
    try:
        with open(RUNS_DIR / orch.launch_id / "orchestrator.log") as fh:
            match = POP_RE.search(fh.read(2000))
        return (int(match.group(1)), int(match.group(2))) if match else None
    except OSError:
        return None


def _orch_model_from_events(events: list) -> str:
    for ev in reversed(events):
        if ev.get("kind") == "selection" and (ev.get("payload") or {}).get("model"):
            return str(ev["payload"]["model"])
    return ""


# --------------------------------------------------------------- adoption ----

def _sandbox_index() -> dict[str, dict]:
    """{agent_id: {sandbox_id, driver_max_seconds, session_path}} for live pi
    sandboxes carrying /etc/zs.json. The running driver's argv is the only
    durable source of the original --max-seconds."""
    try:
        app = modal.App.lookup(pi_sandbox.APP_NAME, create_if_missing=True)
        sandboxes = list(modal.Sandbox.list(app_id=app.app_id))
    except Exception:
        return {}
    found = {}
    for sb in sandboxes:
        try:
            _, out, _ = pi_sandbox.run(sb, PROBE_CMD)
            cfg_txt, _, rest = (out or "").partition("@@@")
            driver_txt, _, session_txt = rest.partition("@@@")
            cfg = json.loads(cfg_txt or "{}")
            aid = cfg.get("ZS_AGENT_ID")
            if not aid:
                continue
            m = re.search(r"--max-seconds\s+(\d+)", driver_txt)
            found[aid] = {
                "sandbox_id": sb.object_id,
                "driver_max_seconds": int(m.group(1)) if m else 0,
                "session_path": session_txt.strip(),
            }
        except Exception:
            continue
    return found


def adopt_all(orch) -> list:
    """Re-attach every still-running agent. Returns adopted Agent objects."""
    live = orch._resume_live
    if not live:
        return []
    index: dict[str, dict] | None = None
    adopted = []
    for meta in live:
        aid = meta["id"]
        sid = meta.get("sandbox_id") or ""
        if not sid or not meta.get("session_path"):
            if index is None:
                index = _sandbox_index()
            entry = index.get(aid) or {}
            sid = sid or entry.get("sandbox_id", "")
            meta["sandbox_id"] = sid
            meta["session_path"] = meta.get("session_path") or entry.get("session_path") or ""
            if entry.get("driver_max_seconds"):
                meta["max_seconds"] = entry["driver_max_seconds"]
        if not sid:
            _finish(orch, meta, "no live sandbox found on resume")
            continue
        agent = _adopt_one(orch, meta)
        if agent:
            orch.agents[aid] = agent
            adopted.append(agent)
            meta["state"] = "adopted"
        else:
            _finish(orch, meta, "adoption failed")
    save_snapshot(orch)
    return adopted


def _adopt_one(orch, meta: dict):
    from core import Agent  # late import: resume is imported by core
    agent = Agent(
        agent_id=meta["id"], island=meta["island"], generation=meta["generation"],
        prompt="", direction=meta["direction"], skills=meta["skills"],
        parent_id=meta.get("parent_id"), hub=orch.hub, model_id=meta["model_id"],
        hub_url=orch.hub_url, gateway_url=orch.gateway_url, log=orch.log,
        max_seconds=meta["max_seconds"], launch_id=orch.launch_id,
    )
    agent.started_at = meta["started_at"]
    agent.turns = int(meta.get("turns") or 0)
    agent.nudges = int(meta.get("nudges") or 0)
    agent.sandbox_id = meta["sandbox_id"]
    agent.session_id = meta.get("session_id") or ""
    paused = meta.get("state") == "paused"
    if agent.adopt(session_path=meta.get("session_path") or "", resume_prompt=not paused):
        if paused:
            agent.state = "paused"
            agent.paused_at = time.time()
            agent.pause_reason = "adopted paused"
        return agent
    return None


def _finish(orch, meta: dict, reason: str) -> None:
    """Mark an un-adoptable agent finished; logs stay on /runs, parentable."""
    sid = meta.get("sandbox_id") or ""
    if sid:
        try:
            modal.Sandbox.from_id(sid).terminate(wait=False)
        except Exception:
            pass
    try:
        orch.hub.event("agent_finished", agent_id=meta["id"], payload={
            "state": "lost", "reason": reason,
            "turns": int(meta.get("turns") or 0)})
    except Exception as error:
        orch.log(f"[{meta['id']}] agent_finished post failed: {error}")
    orch.log(f"[{meta['id']}] not adopted: {reason}")
