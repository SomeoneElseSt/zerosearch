"""Resume support: rebuild orchestrator state from durable sources, adopt sandboxes.

`run.py start --resume <launch_id>` restarts the population loop on the SAME
launch id. State is rebuilt from hub events + the zerosearch-hub-state Dict +
/runs/<launch>/agents.json (written by this code on every spawn/adopt/pause/
retire). Live agent sandboxes are re-adopted: identity via /etc/zs.json, stale
procs cleared, driver.py re-launched with `pi --session <path>` so the agent
resumes its session with full history. Paused agents are adopted without a
prompt and stay paused until the main agent continues or stops them.
"""

import json
import os
import re
import time
from pathlib import Path

import modal

import pi_sandbox  # noqa: E402  (sandbox dir added by core.py)

RUNS_DIR = Path("/runs")
STATE_DICT_NAME = "zerosearch-hub-state"
AGENTS_SNAPSHOT = "agents.json"
RUNS_VOLUME_NAME = "zerosearch-runs"
HUB_VOLUME_NAME = "zerosearch-hub"
AGENT_SEQ_RE = re.compile(r"-w?(\d+)$")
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
    """Event timestamps are ISO strings (hub writes +00:00, zs writes Z)."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        import datetime

        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def direction_for_resume(dir_id: str) -> dict:
    """Minimal direction dict for an adopted agent (director mode only uses the id)."""
    return {"id": dir_id or "resumed", "title": dir_id or "resumed", "brief": ""}


def direction_slug(title: str) -> str:
    cleaned = "".join(c if c.isalnum() else "-" for c in title.lower())
    return "-".join(part for part in cleaned.split("-") if part) or "direction"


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
            "seq": orch.seq,
            "started_at": orch.started_at,
            # Main-agent commands / reports already handled: a resumed process
            # must never execute them twice (spawn floods, duplicate replies).
            "dedupe": orch.dedupe_state() if hasattr(orch, "dedupe_state") else {},
            "review": orch.review_state() if hasattr(orch, "review_state") else {},
            "scout": orch.scout_state() if hasattr(orch, "scout_state") else {},
            "portfolio": orch.portfolio_state() if hasattr(orch, "portfolio_state") else {},
            "config": {
                "population": orch.population_size,
                "model_ids": orch.model_ids,
                "agent_max_seconds": orch.agent_max_seconds,
                "deadline_epoch": orch.deadline,
            },
            "agents": {
                a.id: {
                    "parent_id": a.parent_id, "skills": a.skills,
                    "model_id": a.model_id, "sandbox_id": a.sandbox_id,
                    "session_id": a.session_id, "state": a.state,
                    "started_at": a.started_at, "max_seconds": a.max_seconds,
                    "direction_id": (a.direction or {}).get("id", ""),
                    "direction": a.direction,
                    "paused_at": getattr(a, "paused_at", 0),
                    "last_running_at": getattr(a, "last_running_at", 0),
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
    """agents.json from the local /runs mount, else from the runs volume.

    Every failure is recorded on orch._snapshot_source: a missing mount, a
    corrupt local file and an unreachable volume must never silently
    look like a launch with no agents.
    """
    local_error = "local missing"
    if getattr(orch, "_local_resume", False):
        local_error = "local inspection"
    else:
        try:
            data = json.loads(snapshot_path(orch).read_text())
            if isinstance(data, dict):
                orch._snapshot_source = "local"
                return data
            local_error = "local invalid"
        except OSError:
            pass
        except ValueError:
            local_error = "local corrupt"
    try:
        raw = b"".join(modal.Volume.from_name(RUNS_VOLUME_NAME).read_file(
            f"{orch.launch_id}/{AGENTS_SNAPSHOT}"))
        data = json.loads(raw)
    except Exception as error:
        orch._snapshot_source = (f"{local_error}; volume unavailable "
                                 f"({type(error).__name__})")
        return {}
    if not isinstance(data, dict):
        orch._snapshot_source = f"{local_error}; volume invalid"
        return {}
    orch._snapshot_source = f"{local_error}; volume"
    return data


# ----------------------------------------------------------- reconstruction --

def _resume_events(orch) -> tuple[list[dict], str]:
    events = orch.hub.events(limit=0)
    prefix = f"{orch.launch_id}-"
    events = [ev for ev in events if str(ev.get("agent_id") or "").startswith(prefix)]
    if events or not getattr(orch, "_local_resume", False):
        return events, "hub"
    try:
        raw = b"".join(modal.Volume.from_name(HUB_VOLUME_NAME).read_file("events.jsonl"))
    except Exception as error:
        return [], f"hub volume unavailable ({type(error).__name__})"
    prefix_bytes = prefix.encode()
    for line in raw.splitlines():
        if prefix_bytes not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and str(ev.get("agent_id") or "").startswith(prefix):
            events.append(ev)
    return events, "hub volume"


def reconstruct(orch) -> str:
    """Fill orch's derived state from durable sources. Returns a summary string."""
    lid = orch.launch_id
    prefix = f"{lid}-"
    explicit = getattr(orch, "_explicit", {})
    snap = _load_snapshot(orch)
    snap_cfg = snap.get("config") or {}
    snap_agents = snap.get("agents") or {}

    events, event_source = _resume_events(orch)
    spawned: dict[str, dict] = {}
    assigned_families = {}
    briefs_by_direction = {}
    first_t = None
    for ev in sorted(events, key=lambda e: str(e.get("t") or "")):
        t = _parse_t(ev.get("t"))
        if t and (first_t is None or t < first_t):
            first_t = t
        aid = str(ev.get("agent_id") or "")
        if not aid.startswith(prefix):
            continue
        kind, p = ev.get("kind"), ev.get("payload") or {}
        if kind == "main_spawn" and aid == f"{lid}-main":
            title = str(p.get("title") or "untitled")
            briefs_by_direction[direction_slug(title)] = {
                "title": title, "brief": str(p.get("brief") or "")}
        elif kind == "agent_family":
            assigned_families[aid] = p.get("family")
        elif kind == "agent_spawned":
            direction_id = str(p.get("direction") or "")
            direction = direction_for_resume(direction_id)
            direction.update(briefs_by_direction.get(direction_id) or {})
            if p.get("family"):
                direction["family"] = p["family"]
            spawned[aid] = {
                "id": aid,
                "direction_id": direction_id, "direction": direction,
                "model_id": str(p.get("model") or ""),
                "parent_id": ev.get("parent_id"),
                "started_at": t or time.time(),
                "max_seconds": orch.agent_max_seconds,
                "sandbox_id": "", "session_id": "",
                "state": "running", "turns": 0, "nudges": 0,
            }
        elif kind in ("agent_finished", "agent_killed") and aid in spawned:
            spawned[aid]["state"] = "terminal"
            spawned[aid]["finished_at"] = t

    # Snapshot wins for per-agent liveness data (sandbox/session ids, turns,
    # paused state).
    for aid, meta in snap_agents.items():
        # The snapshot is the primary source: it still rebuilds an agent when
        # the hub events are pruned or unavailable.
        spawned.setdefault(aid, {
            "id": aid, "direction_id": meta.get("direction_id") or "",
            "model_id": meta.get("model_id") or "",
            "parent_id": meta.get("parent_id"),
            "started_at": float(meta.get("started_at") or time.time()),
            "max_seconds": int(meta.get("max_seconds") or orch.agent_max_seconds),
            "sandbox_id": "", "session_id": "",
            "state": "running", "turns": 0, "nudges": 0,
        })
        spawned[aid].update({k: meta.get(k) for k in
                             ("sandbox_id", "session_id", "turns", "nudges",
                              "started_at", "max_seconds", "direction", "paused_at",
                              "last_running_at")
                             if meta.get(k) not in (None, "")})
        if meta.get("state") in ("done", "killed", "error", "stopped"):
            spawned[aid]["state"] = "terminal"
        elif meta.get("state") == "paused":
            # Still alive, waiting for the main agent's decision.
            spawned[aid]["state"] = "paused"

    # Config: snapshot > launch record > defaults.
    launch_ok = False
    try:
        st = modal.Dict.from_name(STATE_DICT_NAME)
        launch_rec = st.get(f"launch:{lid}") or {}
        launch_ok = bool(launch_rec)
    except Exception:
        launch_rec = {}
    if not explicit.get("population"):
        orch.population_size = int(snap_cfg.get("population")
                                   or launch_rec.get("population")
                                   or orch.population_size)
    if not explicit.get("deadline_epoch"):
        orch.deadline = float(snap_cfg.get("deadline_epoch")
                              or launch_rec.get("deadline") or orch.deadline)
    if not explicit.get("agent_max_seconds"):
        orch.agent_max_seconds = int(
            snap_cfg.get("agent_max_seconds") or launch_rec.get("agent_max_seconds")
            or orch.agent_max_seconds)
    if not explicit.get("model_ids"):
        seen, ids = set(), []
        for ev in events:
            aid = str(ev.get("agent_id") or "")
            if ev.get("kind") == "agent_spawned" and aid.startswith(prefix):
                mid = str((ev.get("payload") or {}).get("model") or "")
                if mid and mid not in seen:
                    seen.add(mid)
                    ids.append(mid)
        orch.model_ids = snap_cfg.get("model_ids") or ids or launch_rec.get("model_ids") or orch.model_ids

    orch.started_at = float(snap.get("started_at") or launch_rec.get("started_at")
                            or first_t or orch.started_at)
    if snap.get("seq"):
        orch.seq = max(orch.seq, int(snap["seq"]))

    for aid, meta in spawned.items():
        match = AGENT_SEQ_RE.search(aid)
        if match:
            orch.seq = max(orch.seq, int(match.group(1)))
        direction = meta.get("direction") or direction_for_resume(meta["direction_id"])
        if not direction.get("family") and assigned_families.get(aid):
            direction["family"] = assigned_families[aid]
        meta["direction"] = direction
    live = [m for m in spawned.values() if m["state"] in ("running", "paused")]
    orch._resume_live = live
    orch._resume_terminal = [m for m in spawned.values() if m["state"] == "terminal"]

    sources = (f"agents.json: {getattr(orch, '_snapshot_source', 'none')}, "
               f"{len(events)} events ({event_source}), "
               f"launch record: {'ok' if launch_ok else 'unavailable'}")
    if not spawned and not events and not launch_rec:
        sources += "  WARNING: no durable source reachable or launch not found"
    return (
        f"resume {lid}: {len(spawned)} agents ({len(live)} live "
        f"[{len([m for m in live if m['state'] == 'paused'])} paused], "
        f"{len(orch._resume_terminal)} terminal), pop={orch.population_size} "
        f"seq={orch.seq} started={time.strftime('%H:%MZ', time.gmtime(orch.started_at))} "
        f"deadline={time.strftime('%H:%MZ', time.gmtime(orch.deadline))} "
        f"models={len(orch.model_ids)} sources=[{sources}]"
    )


# --------------------------------------------------------------- adoption ----

def _sandbox_index() -> dict[str, dict]:
    """{agent_id: {sandbox_id, driver_max_seconds, session_path}} for live pi
    sandboxes carrying /etc/zs.json. The running driver's argv is the only
    durable source of the original --max-seconds."""
    try:
        app = modal.App.lookup(pi_sandbox.APP_NAME)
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
    """Re-attach every still-running (or paused) agent. Returns adopted Agent objects."""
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


def _agent_from_meta(orch, meta: dict):
    """Build the Agent for a resume entry. Snapshot entries written by older
    code may lack skills/direction/max_seconds/started_at/model_id: default
    every one of them instead of trusting the snapshot to be complete."""
    from core import Agent  # late import: resume is imported by core
    direction = meta.get("direction") or direction_for_resume(meta.get("direction_id") or "")
    model_id = meta.get("model_id") or (orch.model_ids[0] if orch.model_ids else "")
    agent = Agent(
        agent_id=meta["id"], prompt="", direction=direction,
        skills=meta.get("skills") or [], parent_id=meta.get("parent_id"), hub=orch.hub,
        model_id=model_id, hub_url=orch.hub_url,
        gateway_url=orch.gateway_url, log=orch.log,
        max_seconds=int(meta.get("max_seconds") or orch.agent_max_seconds or 2700),
        launch_id=orch.launch_id,
    )
    agent.started_at = float(meta.get("started_at") or time.time())
    agent.turns = int(meta.get("turns") or 0)
    agent.nudges = int(meta.get("nudges") or 0)
    agent.sandbox_id = meta.get("sandbox_id") or ""
    agent.session_id = meta.get("session_id") or ""
    return agent


def _adopt_one(orch, meta: dict):
    agent = _agent_from_meta(orch, meta)
    paused = meta.get("state") == "paused"
    if agent.adopt(session_path=meta.get("session_path") or "", resume_prompt=not paused):
        if paused:
            agent.state = "paused"
            agent.paused_at = meta.get("paused_at") or time.time()
            agent.pause_reason = "adopted paused"
            agent.last_running_at = (meta.get("last_running_at") or meta.get("paused_at")
                                     or agent.started_at)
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
