"""Offline test for director mode (no Modal, no hub): stub hub + fake agents.

Run: cd orchestrator && uv run --with modal python test_director.py
"""

import queue
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "sandbox"))

import briefs  # noqa: E402
import core  # noqa: E402
import director  # noqa: E402
import portfolio  # noqa: E402
import resume  # noqa: E402

LAUNCH = "L"
MAIN_ID = f"{LAUNCH}-main"
SUB_ID = f"{LAUNCH}-a0-g1-001"
SUB2_ID = f"{LAUNCH}-a0-g1-002"


class StubHub:
    """Canned event stream per kind; records posted events."""

    def __init__(self, events_by_kind):
        self.events_by_kind = events_by_kind
        self.posted = []

    def events(self, kind=None, agent_id=None, limit=50, since=None):
        return list(self.events_by_kind.get(kind, []))

    def event(self, kind, agent_id="orchestrator", parent_id=None, payload=None, **kwargs):
        self.posted.append({"kind": kind, "agent_id": agent_id, "payload": payload or {}})
        return True

    def budget(self, agent_id):
        return {"spent": 0.0, "cap": 30.0}


class FakeAgent:
    def __init__(self, agent_id, state="running"):
        self.id = agent_id
        self.state = state
        self.sent = []
        self.last_text = ""
        self.turns = 0
        self.turn_started_t = time.time()
        self.wrap_nudged = False
        self.last_activity = ""
        self.last_record_t = time.time()
        self.last_progress_t = time.time()
        self.paused_at = 0
        self.pause_reason = ""
        self.stop_reason = ""
        self.exit_code = None
        self.sandbox = None
        self.records = queue.Queue()
        self.direction = {"id": "d", "title": "T", "brief": ""}
        self.supervised = False
        self.resupervise = False
        self.abort_requested = False
        self.abort_at = 0.0
        self.retired = False
        self.submit_soft_steered = False
        self.submit_hard_steered = False
        self.nudges = 0
        self.send_ok = True
        self.proc_alive = None  # None: alive iff running

    def send(self, command):
        self.sent.append(command)
        return self.send_ok

    def proc_running(self):
        if self.proc_alive is not None:
            return self.proc_alive
        return self.state == "running"


def event(kind, agent_id, payload, t="2026-01-01T00:00:10Z"):
    return {"t": t, "kind": kind, "agent_id": agent_id, "payload": payload}


def make_orchestrator(events_by_kind):
    orch = director.DirectorOrchestrator({
        "launch_id": LAUNCH, "population": 1, "log_path": "/tmp/test_director.log"})
    orch.hub = StubHub(events_by_kind)
    orch.population_size = 1
    orch.model_ids = ["model-a"]
    orch.deadline = time.time() + 3600
    orch.agents = {MAIN_ID: FakeAgent(MAIN_ID), SUB_ID: FakeAgent(SUB_ID)}
    orch._main_seen = set()
    orch._main_since = None
    orch._main_init = False
    orch._report_seen = set()
    orch._report_since = None
    orch._pending_to_main = []
    orch.supervise_started = []
    orch._append_transcript = lambda agent, entry: None
    orch._persist_session = lambda agent: None
    orch._persist_sandbox_fs = lambda agent: None
    orch._persist_agents = lambda: None
    orch._start_supervise = lambda agent: orch.supervise_started.append(agent.id)
    return orch


def test_forward_reports():
    events = {
        "report": [event("report", SUB_ID, {"text": "registered 40% on tile 1"})],
        "finding": [
            event("finding", SUB_ID, {"kind": "llm_429", "model": "old"}),
            event("finding", SUB_ID, {"kind": "note", "title": "GPS prior helps"}),
        ],
    }
    orch = make_orchestrator(events)
    main = orch.agents[MAIN_ID]
    orch._forward_reports()
    assert len(main.sent) == 1, f"expected one batched message, got {main.sent}"
    text = main.sent[0]["message"]
    assert text.startswith("[Reports]"), text
    assert "registered 40% on tile 1" in text, text
    assert "GPS prior helps" in text, text
    assert "llm_429" not in text, text
    assert "[Status]" in text, text
    assert "Portfolio (last 60 min):" in text, text
    orch._forward_reports()
    assert len(main.sent) == 1, "reports must be deduped"
    return "forward_reports: 2 events batched into 1 message, legacy 429 skipped, deduped"


def test_report_aborts_then_pauses():
    events = {"report": [event("report", SUB_ID, {"text": "dead end: 12% registered"})]}
    orch = make_orchestrator(events)
    sub, main = orch.agents[SUB_ID], orch.agents[MAIN_ID]
    orch._forward_reports()
    assert sub.sent == [{"cmd": "abort"}], sub.sent
    assert sub.abort_requested and sub.state == "running", "abort, then wait for the turn to settle"
    assert "dead end: 12% registered" in main.sent[0]["message"]
    # the aborted turn settles: pause quietly, the report was already forwarded
    orch._on_settled(sub, {"text": "partial text"})
    assert sub.state == "paused", sub.state
    assert sub.paused_at > 0
    assert len(main.sent) == 1, "the aborted turn must not be forwarded twice"
    assert not any(c["cmd"] == "prompt" for c in sub.sent), sub.sent
    return "report: abort sent, then paused on settle, no double forward, no continue prompt"


def test_turn_settle_forwards_and_pauses():
    orch = make_orchestrator({})
    sub, main = orch.agents[SUB_ID], orch.agents[MAIN_ID]
    orch._on_settled(sub, {"text": "registered 42% on tile 1; path /runs/L/x/out"})
    assert sub.state == "paused", sub.state
    assert sub.sent == [], f"never send CONTINUE_PROMPT: {sub.sent}"
    assert len(main.sent) == 1, main.sent
    message = main.sent[0]["message"]
    assert f"{SUB_ID[len(LAUNCH) + 1:]} report (turn end): registered 42%" in message, message
    assert "[Paused]" in message and SUB_ID in message, message
    assert "zs continue" in message and "zs stop" in message, message
    return "turn settle: final text forwarded as a report, agent paused, no continue prompt"


def test_continue_and_stop():
    events = {"main_continue": [event("main_continue", MAIN_ID,
                                       {"agent_id": SUB_ID, "message": "try the GPS prior"})]}
    orch = make_orchestrator(events)
    sub, main = orch.agents[SUB_ID], orch.agents[MAIN_ID]
    sub.state = "paused"
    sub.paused_at = time.time()
    sub.proc_alive = True  # the driver is still alive: no relaunch needed
    orch._execute_main_commands()
    assert sub.sent == [{"cmd": "prompt", "message": "try the GPS prior"}], sub.sent
    assert sub.state == "running", sub.state
    assert orch.supervise_started == [SUB_ID], orch.supervise_started
    # Success acks are batched into the next message footer, not sent as turns.
    assert main.sent == [], main.sent
    footer = orch._report_footer()
    assert "[Actions]" in footer and "Continued" in footer, footer
    orch.hub.events_by_kind = {"main_stop": [event(
        "main_stop", MAIN_ID, {"agent_id": SUB_ID, "reason": "direction exhausted"},
        t="2026-01-01T00:00:11Z")]}
    orch._execute_main_commands()
    assert sub.state == "stopped", sub.state
    finished = [p for p in orch.hub.posted if p["kind"] == "agent_finished"]
    assert len(finished) == 1 and finished[0]["payload"]["state"] == "stopped", finished
    assert "Stopped" in orch._report_footer(), orch._acks
    # commands are deduped: nothing sent twice
    orch._execute_main_commands()
    assert sub.sent == [{"cmd": "prompt", "message": "try the GPS prior"}], sub.sent
    return "continue/stop: continue prompts the paused agent and restarts supervision, stop retires it"


def test_pause_timeout():
    orch = make_orchestrator({})
    sub = orch.agents[SUB_ID]
    sub.state = "paused"
    sub.paused_at = time.time() - director.PAUSE_TIMEOUT_SECONDS - 1
    orch._check_pause_timeouts()
    assert sub.state == "stopped", sub.state
    assert any(p["kind"] == "agent_finished" for p in orch.hub.posted), orch.hub.posted
    assert "stopped automatically" in orch.agents[MAIN_ID].sent[-1]["message"]
    return "pause timeout: a paused agent with no decision after 600s is stopped and main is told"


def test_paused_watchdog_and_slots():
    orch = make_orchestrator({})
    sub, main = orch.agents[SUB_ID], orch.agents[MAIN_ID]
    sub.state = "paused"
    sub.last_record_t = time.time() - 10 ** 6
    sub.turn_started_t = time.time() - 10 ** 6
    orch._check_watchdog(sub)
    assert sub.sent == [], f"paused agents must get no idle nudges: {sub.sent}"
    # slots: a paused agent counts against the population
    orch._main_spawn_command(main, {"title": "new", "brief": "do x"})
    assert len(orch.agents) == 2, "no spawn while a paused agent holds the only slot"
    assert "paused" in main.sent[-1]["message"], main.sent[-1]
    assert len([a for a in orch._subagents() if a.state == "paused"]) == 1
    return "paused agents: watchdog skipped, and they count toward the population slots"


def test_timestamps():
    # Real hub timestamps are datetime.now(timezone.utc).isoformat() -> +00:00 offset.
    stamp = "2026-12-06T06:14:56.972209+00:00"
    epoch = director.epoch_of(stamp)
    assert epoch is not None, "hub timestamp must parse"
    assert abs(director.epoch_of(director.iso(epoch)) - epoch) < 1e-3, "iso/epoch round-trip"
    assert director.iso(epoch).endswith("+00:00"), director.iso(epoch)
    assert director.iso(epoch).startswith("2026-12-06T06:14:56."), director.iso(epoch)
    # zs writes Z-suffixed stamps too: both formats must parse.
    assert director.epoch_of("2026-12-06T06:14:56Z") is not None
    # hub/app.py: `if since and str(ev.get("t")) <= since: continue` (string compare).
    # With a Z-formatted since, an event in the same second was skipped.
    assert not stamp <= director.iso(epoch - director.REPORT_OVERLAP_SECONDS)
    orch = make_orchestrator({})
    orch._main_since = stamp
    assert orch._since(stamp, False) == director.iso(
        epoch - director.REPORT_OVERLAP_SECONDS), orch._since(stamp, False)
    return "timestamps: +00:00 hub format parsed, iso() matches the hub since filter"


def test_main_respawn():
    orch = make_orchestrator({})
    orch.agents.pop(MAIN_ID)
    calls = []

    def fake_spawn(restarted=False):
        calls.append(restarted)
        orch.agents[MAIN_ID] = FakeAgent(MAIN_ID)
        return orch.agents[MAIN_ID]

    orch._spawn_main = fake_spawn
    orch._last_main_spawn = 0.0
    orch._ensure_main()
    assert calls == [False], calls  # missing on a fresh launch: no restart line
    orch._ensure_main()
    assert calls == [False], "a running main agent must not be respawned"
    orch.agents[MAIN_ID].state = "done"
    orch._ensure_main()
    assert calls == [False], "respawn must be rate-limited to once per 5 min"
    orch._last_main_spawn = time.time() - director.MAIN_RESPAWN_SECONDS - 1
    orch._ensure_main()
    assert calls == [False, True], calls  # not running + window elapsed: restart line
    return "main respawn: respawns a dead main agent at most once per 5 min, marks it restarted"


def test_restart_prompt():
    orch = make_orchestrator({})
    orch.agents[MAIN_ID].state = "done"
    orch._last_main_spawn = 0.0
    captured = {}

    class FakeSandboxAgent(FakeAgent):
        def __init__(self, **kwargs):
            super().__init__(kwargs["agent_id"])
            captured["prompt"] = kwargs["prompt"]

        def start(self):
            return True

    original = director.core.Agent
    director.core.Agent = FakeSandboxAgent
    try:
        orch._spawn_main(restarted=True)
    finally:
        director.core.Agent = original
    first = f"You were restarted. Read /runs/{LAUNCH}/main_notes.md and zs agents to recover state."
    assert captured["prompt"].splitlines()[0] == first, captured["prompt"][:200]
    return "restart prompt: first line points at main_notes.md and zs agents"


def test_subagent_prompt():
    prompt = briefs.format_subagent_prompt(
        agent_id=SUB_ID, direction={"id": "d", "title": "T", "brief": "B"},
        problem="problem", deadline="2026-12-06T11:00:00Z")
    assert "zs report" in prompt, "prompt must tell the agent to report"
    assert "You have ONE task" in prompt, "one-task rule missing"
    assert "reporting ends your turn and the orchestrator decides whether you continue" in prompt
    assert "Each agent receives one verification" not in prompt
    assert "The verifier judges candidates binary" not in prompt
    assert "The orchestrator sends your next instruction after each report" not in prompt
    assert "Start now: check the archive, pick your first small experiment, run it, report." in prompt
    main = briefs.format_main_prompt(LAUNCH, "problem", "deadline", 3, ["m1"])
    assert "zs continue" in main and "zs stop" in main and "paused" in main
    assert "Keep a 10th man" in main, "main prompt must explain the 10th man"
    return "prompts: sub-agent one-task/report rule, main prompt explains paused/continue/stop"


def test_resume_dedupe():
    spawn = event("main_spawn", MAIN_ID, {"title": "old direction", "brief": "b"},
                  t="2026-01-01T00:00:20Z")
    report = event("report", SUB_ID, {"text": "old report"}, t="2026-01-01T00:00:21Z")
    orch = make_orchestrator({"main_spawn": [spawn], "report": [report]})
    orch.resume_id = LAUNCH
    orch.restore_dedupe_state({
        "main_since": "2026-01-01T00:00:21Z",
        "main_seen": [list(director.event_key(spawn))],
        "report_since": "2026-01-01T00:00:21Z",
        "report_seen": [list(director.event_key(report))],
    })
    main, sub = orch.agents[MAIN_ID], orch.agents[SUB_ID]
    orch._execute_main_commands()
    orch._forward_reports()
    assert len(orch.agents) == 2, "an already-handled main_spawn must not spawn again"
    assert main.sent == [], f"no replayed command replies: {main.sent}"
    assert sub.sent == [], "an already-forwarded report must not abort/pause the agent again"
    return "resume dedupe: handled main commands and forwarded reports are never re-executed"


def test_dedupe_snapshot():
    import json as _json
    import tempfile

    orch = make_orchestrator({})
    orch._main_since = "2026-01-01T00:00:21Z"
    orch._main_seen = {("2026-01-01T00:00:20Z", "main_spawn", MAIN_ID, '{"brief": "b"}')}
    orch._report_since = "2026-01-01T00:00:22Z"
    orch._report_seen = {("2026-01-01T00:00:21Z", "report", SUB_ID, '{"text": "x"}')}
    data = _json.loads(_json.dumps(orch.dedupe_state()))  # through agents.json
    fresh = make_orchestrator({})
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "agents.json"
        path.write_text(_json.dumps({"dedupe": data}))
        original = resume.snapshot_path
        resume.snapshot_path = lambda orch_: path
        try:
            fresh._restore_snapshot_state()
        finally:
            resume.snapshot_path = original
    assert fresh._main_seen == orch._main_seen, fresh._main_seen
    assert fresh._report_seen == orch._report_seen, fresh._report_seen
    assert fresh._main_since == orch._main_since
    assert fresh._report_since == orch._report_since
    return "dedupe state: persisted in agents.json and restored after the handoff"


def test_no_budget_kill():
    orch = make_orchestrator({})
    orch.hub.budget = lambda agent_id: {"spent": 1e9, "cap": 1.0}
    sub = orch.agents[SUB_ID]
    orch._on_settled(sub, {"text": "still working"})
    assert sub.state == "paused", sub.state
    assert not any(p["kind"] == "budget_exceeded" for p in orch.hub.posted), orch.hub.posted
    return "no budget kill: a settled agent pauses even with a huge reported spend"


LIVE = "816a5b304d1244fbae22bef5af7d1b77"
# The shape of /runs/816a5b30.../agents.json from the live director launch
# (values trimmed, one agent marked paused): a later --resume onto this code
# must reconstruct it.
LIVE_SNAPSHOT = {
    "launch_id": LIVE, "saved_at": 1796542500.0, "seq": 8, "seed_cursor": {},
    "used_directions": ["main", "verifier-contract-forensics-controlled-probe-submissions"],
    "started_at": 1796540540.0,
    "config": {
        "population": 8, "islands": 2,
        "model_ids": ["stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct"],
        "checker_model_id": "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct",
        "orchestrator_model_id": "stiven-martinez--ep-zerosearch-orch-kimi-server.us-west.modal.direct",
        "budget_cap": 1000000.0, "global_budget_cap": 1000000.0,
        "agent_max_seconds": 2700, "deadline_epoch": 1796583600.0,
    },
    "agents": {
        f"{LIVE}-main": {
            "island": -1, "generation": 0, "parent_id": None, "skills": [],
            "model_id": "subq-savant-latest", "sandbox_id": "sb-01M952JPS30CFYNENPGEDCJ2P8",
            "session_id": "01a24a29-664b-7090-ad2b-06b5b9ba07d9", "state": "running",
            "started_at": 1796540552.5117083, "max_seconds": 43047,
            "direction_id": "main", "turns": 2, "nudges": 0},
        f"{LIVE}-a0-g1-001": {
            "island": 0, "generation": 1, "parent_id": None, "skills": [],
            "model_id": "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct",
            "sandbox_id": "sb-01M952YTD1PJ4FMWAPRW6TJWB3",
            "session_id": "01a24a2f-72ac-77ed-a82f-9f44c1728db7", "state": "running",
            "started_at": 1796540949.6201553, "max_seconds": 2700,
            "direction_id": "verifier-contract-forensics-controlled-probe-submissions",
            "turns": 0, "nudges": 0},
        f"{LIVE}-a0-g1-002": {
            "island": 0, "generation": 1, "parent_id": None, "skills": [],
            "model_id": "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct",
            "sandbox_id": "sb-01M952YZKPDFXYK0Y8DSMF64MG",
            "session_id": "01a24a2f-8930-7668-9579-c036fc0200b4", "state": "paused",
            "started_at": 1796540954.9589248, "max_seconds": 2700,
            "direction_id": "vggt-windows-anchored-stitched-to-mapillary-poses",
            "turns": 1, "nudges": 0},
    },
}


def test_resume_live_launch_shape():
    import json as _json
    import tempfile
    import types

    orch = make_orchestrator({})
    orch.launch_id = LIVE
    orch.agents = {}
    orch.population_size = 2
    orch.model_ids = []
    orch.deadline = 0.0
    orch.agent_max_seconds = 0

    class StubDict:
        def get(self, key, default=None):
            if key.startswith("launch:"):
                return {"deadline": LIVE_SNAPSHOT["config"]["deadline_epoch"],
                        "population": LIVE_SNAPSHOT["config"]["population"]}
            return default

    stub_modal = types.SimpleNamespace(
        Dict=types.SimpleNamespace(from_name=lambda name: StubDict()))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "agents.json"
        path.write_text(_json.dumps(LIVE_SNAPSHOT))
        original_path, original_modal = resume.snapshot_path, resume.modal
        resume.snapshot_path = lambda o: path
        resume.modal = stub_modal
        try:
            summary = resume.reconstruct(orch)
        finally:
            resume.snapshot_path, resume.modal = original_path, original_modal
    assert "3 agents (3 live [1 paused]" in summary, summary
    assert orch.population_size == 8, orch.population_size
    assert orch.deadline == LIVE_SNAPSHOT["config"]["deadline_epoch"], orch.deadline
    assert orch.agent_max_seconds == 2700, orch.agent_max_seconds
    assert orch.seq == 8, orch.seq
    assert len(orch._resume_live) == 3 and orch._resume_terminal == [], (
        len(orch._resume_live), orch._resume_terminal)
    paused = [m for m in orch._resume_live if m["state"] == "paused"]
    assert len(paused) == 1 and paused[0]["id"].endswith("002"), paused
    assert paused[0]["direction"]["id"].startswith("vggt-windows"), paused[0]["direction"]
    return "resume: the live launch's agents.json shape reconstructs 3 live agents (1 paused)"


def test_deprecated_mode_flag_still_parses():
    import contextlib
    import io
    import json as _json

    import run as run_mod

    argv = sys.argv
    sys.argv = ["run.py", "start", "--mode", "ga", "--dry-run",
                "--hub-url", "http://hub", "--gateway-url", "http://gw"]
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            code = run_mod.main()
    finally:
        sys.argv = argv
    config = _json.loads(buffer.getvalue())
    assert code == 0, code
    assert "mode" not in config, config
    return "cli: --mode ga still parses and is ignored (director is the only mode)"


def test_snapshot_volume_fallback():
    import json as _json
    import types

    orch = make_orchestrator({})
    orch.launch_id = LIVE

    class StubVolume:
        def read_file(self, path):
            assert path == f"{LIVE}/agents.json", path
            return [_json.dumps({"launch_id": LIVE, "agents": {}}).encode()]

    stub_modal = types.SimpleNamespace(
        Dict=types.SimpleNamespace(from_name=lambda name: {}),
        Volume=types.SimpleNamespace(from_name=lambda name: StubVolume()))
    original_path, original_modal = resume.snapshot_path, resume.modal
    resume.snapshot_path = lambda o: Path("/nonexistent-launch/agents.json")
    resume.modal = stub_modal
    try:
        data = resume._load_snapshot(orch)
    finally:
        resume.snapshot_path, resume.modal = original_path, original_modal
    assert data == {"launch_id": LIVE, "agents": {}}, data
    return "snapshot: falls back to the runs volume when /runs is not mounted (local dry-run)"


def test_snapshot_corrupt_local_falls_back_to_volume():
    import json as _json
    import tempfile
    import types

    orch = make_orchestrator({})
    orch.launch_id = LIVE

    class StubVolume:
        def read_file(self, path):
            assert path == f"{LIVE}/agents.json", path
            return [_json.dumps({"launch_id": LIVE, "agents": {}}).encode()]

    stub_modal = types.SimpleNamespace(
        Dict=types.SimpleNamespace(from_name=lambda name: {}),
        Volume=types.SimpleNamespace(from_name=lambda name: StubVolume()))
    original_path, original_modal = resume.snapshot_path, resume.modal
    with tempfile.TemporaryDirectory() as tmp:
        corrupt = Path(tmp) / "agents.json"
        corrupt.write_text("{not json")
        resume.snapshot_path = lambda o: corrupt
        resume.modal = stub_modal
        try:
            data = resume._load_snapshot(orch)
        finally:
            resume.snapshot_path, resume.modal = original_path, original_modal
    assert data == {"launch_id": LIVE, "agents": {}}, data
    assert "local corrupt" in orch._snapshot_source, orch._snapshot_source
    assert "volume" in orch._snapshot_source, orch._snapshot_source
    return "snapshot: a corrupt local agents.json still falls back to the runs volume"


def test_reconstruct_reports_unreachable_sources():
    import types

    orch = make_orchestrator({})
    orch.launch_id = LIVE

    class ExplodingVolume:
        def read_file(self, path):
            raise RuntimeError("no credentials")

    class ExplodingDict:
        def get(self, key, default=None):
            raise RuntimeError("no credentials")

    stub_modal = types.SimpleNamespace(
        Dict=types.SimpleNamespace(from_name=lambda name: ExplodingDict()),
        Volume=types.SimpleNamespace(from_name=lambda name: ExplodingVolume()))
    original_path, original_modal = resume.snapshot_path, resume.modal
    resume.snapshot_path = lambda o: Path("/nonexistent-launch/agents.json")
    resume.modal = stub_modal
    try:
        summary = resume.reconstruct(orch)
    finally:
        resume.snapshot_path, resume.modal = original_path, original_modal
    assert "0 agents" in summary, summary
    assert "volume unavailable" in summary, summary
    assert "no durable source reachable" in summary, summary
    return "resume summary: an unreachable snapshot/launch record is reported, not a silent 0"


def test_local_resume_uses_committed_volumes():
    import json
    from unittest.mock import patch

    orch = make_orchestrator({})
    orch._local_resume = True
    orch.launch_id = LIVE
    running_id, finished_id = f"{LIVE}-w054", f"{LIVE}-w055"
    saved = {
        "launch_id": LIVE,
        "agents": {running_id: {"state": "paused", "direction_id": "survey"}},
    }
    events = [
        event("agent_spawned", finished_id, {"direction": "example"}),
        event("agent_finished", finished_id, {}, t="2026-01-01T00:00:20Z"),
        event("agent_spawned", "unrelated-w777", {}),
    ]
    volume_files = {
        ("zerosearch-runs", f"{LIVE}/agents.json"): json.dumps(saved),
        ("zerosearch-hub", "events.jsonl"): "\n".join(map(json.dumps, events)),
    }

    class Volume:
        def __init__(self, name):
            self.name = name

        def read_file(self, path):
            return [volume_files[self.name, path].encode()]

    launch = {"population": 14, "deadline": 1_800_000_000, "model_ids": ["model-a"]}
    with (
        patch.object(resume.modal.Volume, "from_name", side_effect=Volume),
        patch.object(resume.modal.Dict, "from_name", return_value={f"launch:{LIVE}": launch}),
        patch.object(resume, "snapshot_path", side_effect=AssertionError("local mount read")),
    ):
        summary = resume.reconstruct(orch)
    assert "2 agents (1 live [1 paused], 1 terminal)" in summary, summary
    assert "seq=55" in summary and "pop=14" in summary, summary
    assert "2 events (hub volume)" in summary and "launch record: ok" in summary, summary
    assert orch._resume_live[0]["id"] == running_id
    assert orch.deadline == launch["deadline"]
    return "local resume: committed snapshot, historical hub events, sequence and launch config restored"


def test_adopt_tolerates_incomplete_snapshot():
    import json as _json
    import tempfile
    import types

    orch = make_orchestrator({})
    orch.launch_id = LIVE
    orch.agents = {}
    orch.agent_max_seconds = 1800
    orch.deadline = 0.0
    # Old snapshot entry: no skills, direction_id, max_seconds, started_at, model_id.
    snapshot = {"launch_id": LIVE, "config": {},
                "agents": {f"{LIVE}-x": {"state": "running"}}}

    class StubDict:
        def get(self, key, default=None):
            return default

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "agents.json"
        path.write_text(_json.dumps(snapshot))
        original_path, original_modal = resume.snapshot_path, resume.modal
        resume.snapshot_path = lambda o: path
        resume.modal = types.SimpleNamespace(
            Dict=types.SimpleNamespace(from_name=lambda name: StubDict()))
        try:
            summary = resume.reconstruct(orch)
        finally:
            resume.snapshot_path, resume.modal = original_path, original_modal
    assert "1 agents (1 live [0 paused], 0 terminal)" in summary, summary
    meta = orch._resume_live[0]
    assert "skills" not in meta, meta  # the key the live resume crashed on
    agent = resume._agent_from_meta(orch, meta)
    assert agent.id == f"{LIVE}-x", agent.id
    assert agent.skills == [], agent.skills
    assert agent.direction["id"] == "resumed", agent.direction
    assert agent.max_seconds == 1800, agent.max_seconds
    assert agent.model_id == "model-a", agent.model_id
    assert agent.started_at > 0 and agent.sandbox_id == "" and agent.session_id == ""
    return "adopt: an incomplete snapshot entry (no skills/direction/max_seconds) still builds an agent"


def test_continue_relaunches_dead_pi():
    events = {"main_continue": [event("main_continue", MAIN_ID,
                                      {"agent_id": SUB_ID, "message": "go on"})]}
    orch = make_orchestrator(events)
    sub, main = orch.agents[SUB_ID], orch.agents[MAIN_ID]
    sub.state = "paused"
    sub.paused_at = time.time()
    relaunched = []
    sub.saved_session = lambda: "session-1"
    sub.relaunch = lambda session="": (relaunched.append(session), True)[1]
    orch._execute_main_commands()
    assert relaunched == ["session-1"], relaunched
    assert sub.sent == [{"cmd": "prompt", "message": "go on"}], sub.sent
    assert sub.state == "running", sub.state
    assert any("Continued" in text for _, text in orch._acks), orch._acks
    assert main.sent == [], main.sent

    # The sandbox refuses input: main is told at once, the agent stays paused,
    # and nothing is acked.
    orch2 = make_orchestrator(events)
    sub2, main2 = orch2.agents[SUB_ID], orch2.agents[MAIN_ID]
    sub2.state = "paused"
    sub2.paused_at = time.time()
    sub2.saved_session = lambda: "session-2"
    sub2.relaunch = lambda session="": True
    sub2.send_ok = False
    orch2._execute_main_commands()
    assert sub2.state == "paused", sub2.state
    assert not orch2._acks, orch2._acks
    assert "Continue failed" in main2.sent[-1]["message"], main2.sent

    # Relaunch impossible: same loud failure, no ack.
    orch3 = make_orchestrator(events)
    sub3, main3 = orch3.agents[SUB_ID], orch3.agents[MAIN_ID]
    sub3.state = "paused"
    sub3.paused_at = time.time()
    sub3.saved_session = lambda: ""
    sub3.relaunch = lambda session="": False
    orch3._execute_main_commands()
    assert sub3.state == "paused" and not orch3._acks, (sub3.state, orch3._acks)
    assert "Continue failed" in main3.sent[-1]["message"], main3.sent
    return "continue: relaunches a dead Pi on the saved session, acks only on a successful write, fails loudly"


def test_driver_queueing():
    import json as _json

    import driver

    d = driver.PiDriver.__new__(driver.PiDriver)
    d.pi = None
    d.busy = False
    d.prompt_inflight = False
    sent = []
    d.send_pi = sent.append

    d.handle_command(_json.dumps({"cmd": "prompt", "message": "one"}))
    d.handle_command(_json.dumps({"cmd": "prompt", "message": "two"}))
    assert "streamingBehavior" not in sent[0], sent[0]
    assert sent[1].get("streamingBehavior") == "followUp", sent[1]

    d.busy = False
    d.prompt_inflight = False
    d.handle_command(_json.dumps({"cmd": "steer", "message": "idle steer"}))
    assert sent[2] == {"type": "prompt", "message": "idle steer"}, sent[2]

    d.busy = True
    d.handle_command(_json.dumps({"cmd": "steer", "message": "mid-turn"}))
    assert sent[3] == {"type": "steer", "message": "mid-turn"}, sent[3]

    d.busy = False
    d.prompt_inflight = True
    d.turns = 0
    original_emit = driver.emit
    driver.emit = lambda record: None
    try:
        d.handle_record({"type": "agent_settled"})
    finally:
        driver.emit = original_emit
    assert d.prompt_inflight is False and d.busy is False
    return "driver: a prompt while processing is queued as followUp, idle steer becomes a prompt"


def test_review_input_builder():
    import reviewer

    hub = StubHub({
        "finding": [event("finding", SUB_ID, {"title": "old idea"}, t="2026-01-01T00:00:00Z"),
                    event("finding", SUB_ID, {"title": "GPS prior helps"}, t="2026-01-01T00:00:01Z")],
        "report": [event("report", SUB_ID, {"text": "registered 40%"}, t="2026-01-01T00:00:02Z")],
    })
    lines = reviewer.collect_findings(hub, LAUNCH)
    assert len(lines) == 3, lines
    assert "old idea" in lines[0] and "GPS prior helps" in lines[1], lines  # newest last
    assert "registered 40%" in lines[2], lines
    capped = reviewer.collect_findings(hub, LAUNCH, max_chars=len(lines[2]) + 1)
    assert capped == [lines[2]], capped  # the newest are kept
    text = reviewer.build_review_input(
        LAUNCH, "notes body", lines, [{"id": SUB_ID, "title": "Contrarian"}])
    assert "notes body" in text and "Contrarian" in text and "registered 40%" in text, text
    long_text = reviewer.build_review_input(LAUNCH, "n" * 1000, ["x" * 5000] * 10, [],
                                            max_chars=2000)
    assert len(long_text) <= 2000 and "truncated" in long_text, len(long_text)
    trend = reviewer.metric_trend(
        "(1) converged on VGGT\n(2) registered fraction 0.42 -> 0.48 in 40 min\n"
        "(3) shared bottleneck: matching")
    assert "0.42 -> 0.48" in trend, trend
    assert reviewer.metric_trend("no numbers") == "n/a"
    return "reviewer input: findings newest-last and capped, notes+agents included, trend extracted"


def test_portfolio_footer():
    orch = make_orchestrator({})
    orch.agents[SUB2_ID] = FakeAgent(SUB2_ID)
    orch.agents[SUB_ID].direction = {"id": "a", "title": "VGGT windows", "brief": ""}
    orch.agents[SUB2_ID].direction = {"id": "b", "title": "VGGT windows", "brief": ""}
    orch._last_review_trend = "registered 0.42 -> 0.48"
    footer = orch._status_footer()
    assert "Portfolio:" in footer, footer
    assert "VGGT windows x2" in footer, footer
    assert "best metric trend: registered 0.42 -> 0.48" in footer, footer
    return "footer: portfolio family counts + last review trend"


def test_portfolio_window():
    now = 50_000
    seen = {"a": ("survey", now), "b": ("survey", now - 3600),
            "c": ("mapping", now - 30), "d": ("mapping", now - 3601)}
    counts = portfolio.counts_by_family(portfolio.window_families(seen, now).values())
    assert counts == {"survey": 2, "mapping": 1}, counts
    assert portfolio.share(counts, "survey") == 2 / 3
    assert portfolio.footer_line(counts) == (
        "Portfolio (last 60 min): survey 2/3 (67%) > 50% target | mapping 1")
    assert portfolio.over_target({"survey": 1, "mapping": 1}) is None
    orch = make_orchestrator({})
    sub = orch.agents[SUB_ID]
    sub.direction["family"] = "survey"
    sub.last_running_at = time.time() - 10
    orch._portfolio_seen[SUB_ID] = ("survey", sub.last_running_at)
    assert orch._portfolio_counts() == {"survey": 1}
    sub.state = "paused"
    assert orch._portfolio_counts() == {"survey": 1}
    sub.last_running_at -= 3600
    orch._portfolio_seen[SUB_ID] = ("survey", sub.last_running_at)
    assert orch._portfolio_counts() == {}
    return "portfolio: exact last-hour boundary, paused history, deduplication and 50% target"


def test_portfolio_crossing_and_override():
    from unittest.mock import patch

    orch = make_orchestrator({})
    orch.population_size = 4
    main = orch.agents[MAIN_ID]
    orch.agents[SUB_ID].direction["family"] = "survey"
    orch._check_portfolio()
    assert "next spawn must use a different family from survey" in main.sent[-1]["message"]
    assert "survey 1/1 (100%)" in orch._report_footer()

    def start(agent):
        agent.state = "running"
        return True

    with patch.object(core.Agent, "start", start):
        orch._main_spawn_command(main, {"title": "Another survey", "brief": "A variant",
                                        "family": "Survey"})
        orch._main_spawn_command(main, {"title": "Map", "family": "mapping"})
        orch._main_spawn_command(main, {"title": "Sample", "family": "sampling"})
    spawned = orch.agents[f"{LAUNCH}-w001"]
    assert spawned.direction["family"] == "survey" and spawned.state == "running"
    assert "one-line justification to main_notes.md" in orch._take_acks()
    events = [e["payload"] for e in orch.hub.posted if e["kind"] == "portfolio"]
    assert events == [
        {"family": "survey", "share": 1.0, "overridden": False, "over_target": True},
        {"family": "survey", "share": 1.0, "overridden": True, "over_target": True},
        {"family": "survey", "share": 0.5, "overridden": False, "over_target": False},
    ], events
    return "portfolio: warns on majority, allows override, and publishes crossings in both directions"


def test_portfolio_family_lookup_failure():
    from unittest.mock import patch

    orch = make_orchestrator({})
    sub = orch.agents[SUB_ID]
    sub.direction["brief"] = "Try a different sampling strategy"
    with patch.object(director.reviewer, "chat", return_value=None) as chat:
        orch._backfill_portfolio([sub])
        orch._backfill_portfolio([sub])
    assert sub.direction["family"] == "unknown"
    assert chat.call_count == 1
    assert sub.direction["brief"] in chat.call_args.args[1]
    assert orch.portfolio_state()["seen"][SUB_ID][0] == "unknown"
    assert {"kind": "agent_family", "agent_id": SUB_ID, "payload": {"family": "unknown"}} in orch.hub.posted
    return "portfolio: a failed reviewer call persists unknown and does not retry on backfill"


def test_zs_portfolio_commands():
    import contextlib
    import io
    import json
    from unittest.mock import patch

    from test_zs_upload import load_zs

    zs = load_zs()
    with (
        patch.object(zs, "post_event", return_value=0) as post,
        patch.object(sys, "argv", ["zs", "spawn", "--title", "Survey", "--brief", "Sample",
                                    "--family", "sampling"]),
    ):
        assert zs.main() == 0
    assert post.call_args.args == (
        "main_spawn", {"title": "Survey", "brief": "Sample", "model": "", "family": "sampling"})

    responses = [
        (200, {"agents": [{"agent_id": SUB_ID}, {"agent_id": SUB2_ID}]}),
        (200, {"events": [event("agent_spawned", SUB_ID, {"family": "sampling"})]}),
        (200, {"events": [event("agent_family", SUB2_ID, {"family": "survey"})]}),
    ]
    output = io.StringIO()
    with (
        patch.object(zs, "hub", side_effect=responses),
        patch.object(sys, "argv", ["zs", "agents"]),
        contextlib.redirect_stdout(output),
    ):
        assert zs.main() == 0
    assert [a["family"] for a in json.loads(output.getvalue())["agents"]] == ["sampling", "survey"]
    return "zs portfolio: spawn forwards the family and agents shows new and backfilled families"


def test_reviewer_live():
    import os

    import reviewer

    if os.environ.get("ZS_REVIEW_LIVE") != "1" or not os.environ.get("MODAL_PROXY_TOKEN_ID"):
        return "skip live Kimi reviewer call (ZS_REVIEW_LIVE=1 + proxy token to run)"
    reply = reviewer.call_reviewer("(no artifacts)")
    assert reply, "live reviewer call returned nothing"
    return "live Kimi reviewer call ok"


def test_review_timing():
    import reviewer

    orch = make_orchestrator({})
    now = time.time()
    assert abs(orch._next_review - (now + reviewer.FIRST_REVIEW_SECONDS)) < 60, \
        orch._next_review - now  # first review 5 min after start
    orch._last_review_at = now - 60
    orch.restore_review_state({"last_review_at": now - 60})
    assert abs(orch._next_review - (now - 60 + reviewer.REVIEW_INTERVAL_SECONDS)) < 60, \
        orch._next_review - now  # resumed 1 min after a review: no double-up
    orch.restore_review_state({"last_review_at": now - 3600})
    assert abs(orch._next_review - (now + reviewer.FIRST_REVIEW_SECONDS)) < 60, \
        orch._next_review - now  # 1h overdue: fire 5 min after this start
    assert orch.review_state() == {"last_review_at": now - 3600}, orch.review_state()
    return "review timing: first review after 5 min, resume keeps the 30-min cadence"


ATOM_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.12345v2</id>
    <title> Some   Title  of a paper </title>
    <summary>Abstract text here.</summary>
    <published>2024-01-02T00:00:00Z</published>
  </entry>
  <entry><id>http://arxiv.org/abs/2401.99999v1</id><title></title><summary>x</summary></entry>
</feed>"""


def test_scout_parsing_and_selection():
    import scout

    queries = scout.parse_queries(
        "```json\n[\"vggt pose estimation\", {\"query\": \"gaussian splat sparse\"}]\n```")
    assert queries == ["vggt pose estimation", "gaussian splat sparse"], queries
    assert scout.parse_queries("no list here") == []
    assert scout.parse_queries("[not json]") == []

    papers = [
        {"title": "Sparse View Synthesis", "abstract": "a", "year": 2024,
         "citations": 5, "arxiv_id": "2401.00001", "url": "u1"},
        {"title": "sparse   view synthesis!", "abstract": "dup", "year": 2025,
         "citations": 99, "arxiv_id": "2401.00002", "url": "u2"},
        {"title": "Old Thing", "abstract": "b", "year": 2019,
         "citations": 1, "arxiv_id": "1901.00001", "url": "u3"},
        {"title": "No Abstract", "abstract": "", "year": 2025,
         "citations": 50, "arxiv_id": "2401.00003", "url": "u4"},
        {"title": "Seen Already", "abstract": "c", "year": 2025,
         "citations": 80, "arxiv_id": "2401.00004", "url": "u5"},
    ]
    kept = scout.select_papers(papers, suggested={"2401.00004"})
    # duplicate titles collapse to the newest/most cited copy
    assert [p["title"] for p in kept] == ["sparse   view synthesis!", "Old Thing"], kept
    many = [{"title": f"Paper {i}", "abstract": "x", "year": 2000 + i % 20,
             "citations": i, "arxiv_id": f"24{i:02d}.0000{i}", "url": f"u{i}"}
            for i in range(30)]
    assert len(scout.select_papers(many, keep=10)) == 10

    arxiv = scout.parse_arxiv(ATOM_FEED)
    assert len(arxiv) == 1, arxiv  # the empty-title entry is dropped
    assert arxiv[0]["title"] == "Some Title of a paper", arxiv[0]
    assert arxiv[0]["arxiv_id"] == "2401.12345" and arxiv[0]["year"] == 2024, arxiv[0]
    assert scout.parse_arxiv(b"not xml") == []

    s2_body = __import__("json").dumps({"data": [{
        "title": "T2", "abstract": "A2", "year": 2023, "citationCount": 7,
        "externalIds": {"ArXiv": "2301.00001v3"}, "url": "https://example/2"}]}).encode()
    s2 = scout.parse_s2(s2_body)
    assert s2[0]["arxiv_id"] == "2301.00001" and s2[0]["citations"] == 7, s2
    assert scout.parse_s2(b"{bad json") == []
    return "scout: queries parsed from fenced JSON, papers deduped/filtered/sorted, feeds parsed"


def test_scout_cadence():
    import reviewer
    import scout

    orch = make_orchestrator({})
    now = time.time()
    assert abs(orch._next_scout - (now + scout.FIRST_SCOUT_SECONDS)) < 60, \
        orch._next_scout - now  # first scout 20 min after start
    assert abs((orch._next_scout - orch._next_review)
               - (scout.FIRST_SCOUT_SECONDS - reviewer.FIRST_REVIEW_SECONDS)) < 60  # +15 min offset
    orch.restore_scout_state({"last_scout_at": now - 60, "suggested": ["a", "b"]})
    assert abs(orch._next_scout - (now - 60 + scout.SCOUT_INTERVAL_SECONDS)) < 60, \
        orch._next_scout - now  # resumed 1 min after a scout: no double-up
    assert orch._suggested_papers == ["a", "b"], orch._suggested_papers
    orch.restore_scout_state({"last_scout_at": now - 3600, "suggested": []})
    assert abs(orch._next_scout - (now + scout.FIRST_SCOUT_SECONDS)) < 60, \
        orch._next_scout - now  # overdue: run 20 min after this start
    assert orch.scout_state()["last_scout_at"] == now - 3600, orch.scout_state()
    return "scout cadence: +20 min first, +15 min after the review, resume keeps 30-min spacing"


def test_scout_delivery():
    import reviewer
    import scout

    orch = make_orchestrator({})
    main = orch.agents[MAIN_ID]
    orch._last_review_text = "review text"
    original_run, original_notes = scout.run_scout, reviewer.read_main_notes
    scout.run_scout = lambda review, notes, suggested: {
        "text": "paper X looks promising", "urls": ["u"], "suggested": ["k1"],
        "queries": ["q"], "papers": 1}
    reviewer.read_main_notes = lambda launch, runs: "notes"
    try:
        orch._run_scout()
    finally:
        scout.run_scout, reviewer.read_main_notes = original_run, original_notes
    literature = [e for e in orch.hub.posted if e["kind"] == "literature"]
    assert literature and literature[0]["payload"]["urls"] == ["u"], orch.hub.posted
    assert "[Literature scout] paper X looks promising" in main.sent[-1]["message"], main.sent
    assert orch._suggested_papers == ["k1"] and orch._last_scout_at > 0
    return "scout delivery: hub literature event + message to main + suggested ids kept"


def test_scout_live():
    import os

    import scout

    if os.environ.get("ZS_SCOUT_LIVE") != "1" or not os.environ.get("MODAL_PROXY_TOKEN_ID"):
        return "skip live literature scout (ZS_SCOUT_LIVE=1 + proxy token to run)"
    result = scout.run_scout("", "", set())
    assert result.get("text"), result
    return "live literature scout ok"


def test_log_per_process_filename():
    import tempfile

    saved_out, saved_err = sys.stdout, sys.stderr
    original_runs = core.RUNS_DIR
    with tempfile.TemporaryDirectory() as tmp:
        core.RUNS_DIR = Path(tmp)
        try:
            orch = make_orchestrator({})
            assert orch.log_path.parent == Path(tmp) / LAUNCH / "logs", orch.log_path
            assert __import__("re").fullmatch(
                r"orchestrator-\d{8}T\d{6}Z\.log", orch.log_path.name), orch.log_path
            orch.log("plain line")
            assert orch.log_path.read_text().count("plain line") == 1
            later = core.per_process_log_path(LAUNCH, orch.started_at + 61)
            assert later != orch.log_path and later.parent == orch.log_path.parent, later
        finally:
            core.RUNS_DIR = original_runs
            sys.stdout, sys.stderr = saved_out, saved_err
    return "log path: one file per process under logs/, legacy orchestrator.log dropped"


def test_problem_line_detection_and_forwarding():
    problems = ("literature scout skipped: no result", "reviewer call FAILED",
                "driver error: boom", "Traceback (most recent call last):",
                "Exception in thread", "timeout waiting for ack",
                "sandbox unreachable")
    for line in problems:
        assert core.is_problem_line(line), line
    for line in ("main agent spawned", "adopted 2/2 live agents (0 paused)",
                 "operator steer -> main agent"):
        assert not core.is_problem_line(line), line

    orch = make_orchestrator({})
    orch.log_forwarder.hub = orch.hub
    orch.log("main agent spawned")
    orch.log("literature scout skipped: no result")
    orch.log_forwarder.stop()
    forwarded = [e for e in orch.hub.posted if e["kind"] == "orch_log"]
    assert len(forwarded) == 1, orch.hub.posted
    payload = forwarded[0]["payload"]
    assert "literature scout skipped" in payload["text"], payload
    assert payload["process_start"] == orch.process_start, payload
    return "problem lines: detected case-insensitively and forwarded as orch_log events"


def test_log_queue_never_blocks_or_raises():
    class ExplodingHub:
        def event(self, *args, **kwargs):
            raise RuntimeError("hub down")

    forwarder = core.HubLogForwarder(ExplodingHub(), process_start="T0", maxsize=2)
    forwarder._ensure_worker = lambda: None  # no consumer: overflow is deterministic
    started = time.time()
    for index in range(10):
        forwarder.submit(f"line {index}")
    assert time.time() - started < 1, "submit blocked"
    assert forwarder.queue.qsize() == 2, forwarder.queue.qsize()
    assert forwarder.queue.get_nowait() == "line 8"  # oldest dropped
    assert forwarder.dropped == 8, forwarder.dropped

    live = core.HubLogForwarder(ExplodingHub(), process_start="T0")
    for index in range(5):
        live.submit(f"line {index}")
    live.stop()  # a raising hub must not escape the sender thread either
    return "hub log queue: bounded, drops oldest, submit never blocks or raises"


def test_background_thread_guard():
    orch = make_orchestrator({})
    lines = []
    orch.log = lines.append

    def explode():
        raise ValueError("scout exploded")

    orch._guarded("literature scout", explode)()
    assert len(lines) == 1, lines
    assert "literature scout thread crashed" in lines[0], lines[0]
    assert "ValueError: scout exploded" in lines[0], lines[0]
    return "thread guard: uncaught review/scout exceptions logged with traceback"


def main():
    checks = (test_forward_reports, test_report_aborts_then_pauses,
              test_turn_settle_forwards_and_pauses, test_continue_and_stop,
              test_pause_timeout, test_paused_watchdog_and_slots, test_timestamps,
              test_main_respawn, test_restart_prompt, test_subagent_prompt,
              test_resume_dedupe, test_dedupe_snapshot, test_no_budget_kill,
              test_resume_live_launch_shape, test_deprecated_mode_flag_still_parses,
              test_snapshot_volume_fallback, test_snapshot_corrupt_local_falls_back_to_volume,
              test_reconstruct_reports_unreachable_sources, test_local_resume_uses_committed_volumes,
              test_adopt_tolerates_incomplete_snapshot,
              test_continue_relaunches_dead_pi, test_driver_queueing,
              test_review_input_builder, test_portfolio_footer, test_portfolio_window,
              test_portfolio_crossing_and_override, test_portfolio_family_lookup_failure,
              test_zs_portfolio_commands,
              test_reviewer_live,
              test_review_timing, test_scout_parsing_and_selection, test_scout_cadence,
              test_scout_delivery, test_scout_live, test_log_per_process_filename,
              test_problem_line_detection_and_forwarding,
              test_log_queue_never_blocks_or_raises, test_background_thread_guard)
    for check in checks:
        print("ok:", check())
    print("all director tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
