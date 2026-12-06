"""Director mode: one main agent directs a population of research agents.

The main agent is itself a Pi agent (subq-savant-latest, 4M context) in its own
Modal Sandbox, created exactly like a sub-agent (core.Agent). Sub-agents report
when they judge it appropriate; every report is forwarded to the main agent as a
message, and the main agent acts through `zs` hub events that this orchestrator
executes (spawn / continue / steer / stop / kill / verify).

A sub-agent's report ENDS its work: the agent is paused (sandbox and Pi session
kept alive, idle) and the main agent decides what happens next. No goal checker,
no extra review loop, no judge voting, no automatic verification queue, no
GA parent selection, no automatic slot backfill.
"""

import datetime
import json
import queue
import threading
import time

import modal

import briefs
import core
import portfolio
import resume
import reviewer
import scout

MAIN_MODEL_ID = "subq-savant-latest"
MAIN_SUFFIX = "main"
MAIN_TICK_SECONDS = 15
REPORT_TEXT_CHARS = 1500
REPORT_OVERLAP_SECONDS = 5  # event t has 1 s resolution: overlap + dedupe
# A paused agent whose report gets no decision in this time is stopped.
PAUSE_TIMEOUT_SECONDS = 600
# After aborting a reported agent, how long to wait for its turn to settle
# before pausing it anyway (the settle record is then discarded).
ABORT_GRACE_SECONDS = 90
# Batched command acks are flushed as one message if no reports arrive in this time.
ACK_FLUSH_SECONDS = 10 * 60

MAIN_COMMAND_KINDS = ("main_spawn", "main_continue", "main_steer", "main_stop",
                      "main_kill", "main_verify")
MAIN_RESPAWN_SECONDS = 5 * 60
# Handled command/report keys kept in the resume snapshot (bounded; the
# persisted latest timestamp covers everything older than the overlap window).
DEDUPE_KEYS_LIMIT = 500
REPORT_KINDS = ("report", "finding", "candidate_submitted", "candidate_rejected",
                "verdict", "agent_finished", "agent_killed", "attention",
                "budget_exceeded")
SKIPPED_FINDING_KINDS = ("llm_429",)  # legacy event kind from the removed spend/LLM path
ACTIVE_STATES = ("running", "paused")


def iso(epoch: float) -> str:
    """Hub timestamp format (hub/app.py now() = datetime.now(timezone.utc).isoformat()).
    The hub's `since` filter is a string comparison, so the format must match exactly."""
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat()


def epoch_of(stamp) -> float | None:
    """UTC epoch for a hub event timestamp; hub writes ISO with a +00:00 offset."""
    try:
        parsed = datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def event_key(event: dict) -> tuple:
    return (str(event.get("t") or ""), str(event.get("kind") or ""),
            str(event.get("agent_id") or ""),
            json.dumps(event.get("payload") or {}, sort_keys=True))


def compact(text: str) -> str:
    return " ".join(str(text or "").split())


class DirectorOrchestrator(core.Orchestrator):
    def __init__(self, config: dict):
        super().__init__(config)
        self._threads: list[threading.Thread] = []
        self._main_seen: set = set()
        self._main_since: str | None = None
        self._main_init = False
        self._report_seen: set = set()
        self._report_since: str | None = None
        self._pending_to_main: list[str] = []
        self._acks: list[tuple[float, str]] = []  # success notes, batched to main
        self._last_main_spawn = 0.0
        self._last_review_at = 0.0
        # First review early (frequent resumes used to reset a 30-min timer
        # forever); a resume keeps the 30-min cadence of the last review.
        self._next_review = time.time() + reviewer.FIRST_REVIEW_SECONDS
        self._review_thread: threading.Thread | None = None
        self._last_review_trend = ""
        self._last_review_text = ""
        # The scout is offset from the review: 20 min after start, then every 30.
        self._last_scout_at = 0.0
        self._suggested_papers: list[str] = []
        self._next_scout = time.time() + scout.FIRST_SCOUT_SECONDS
        self._scout_thread: threading.Thread | None = None
        # Recent activity retained for agents no longer attached after adoption.
        self._portfolio_seen: dict[str, tuple[str, float]] = {}
        self._portfolio_dominant: str | None = None

    # ---- identity helpers ----------------------------------------------

    def _main_id(self) -> str:
        return f"{self.launch_id}-{MAIN_SUFFIX}"

    def main_agent(self) -> core.Agent | None:
        return self.agents.get(self._main_id())

    def _subagents(self, states: tuple = ACTIVE_STATES) -> list:
        main_id = self._main_id()
        return [a for a in self.agents.values()
                if a.id != main_id and a.state in states]

    def _running_subagents(self) -> list:
        return self._subagents(("running",))

    def _paused_subagents(self) -> list:
        return self._subagents(("paused",))

    def _deadline_text(self) -> str:
        return datetime.datetime.fromtimestamp(
            self.deadline, datetime.timezone.utc).isoformat()

    def _start_supervise(self, agent: core.Agent) -> None:
        """One supervise thread per agent; restarted on demand (continue)."""
        agent.supervised = True

        def target() -> None:
            try:
                self.supervise(agent)
            finally:
                agent.supervised = False
                if getattr(agent, "resupervise", False):
                    agent.resupervise = False
                    self._start_supervise(agent)

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        self._threads.append(thread)

    # ---- main agent -----------------------------------------------------

    def _spawn_main(self, restarted: bool = False) -> core.Agent | None:
        remaining = int(self.deadline - time.time())
        if remaining < 120:
            self.log("main agent not spawned: less than 120s to the deadline")
            return None
        prompt = briefs.format_main_prompt(
            launch_id=self.launch_id, problem=self.problem,
            deadline=self._deadline_text(), population=self.population_size,
            model_ids=self.model_ids)
        if restarted:
            prompt = (f"You were restarted. Read /runs/{self.launch_id}/main_notes.md "
                      f"and zs agents to recover state.\n\n" + prompt)
        agent = core.Agent(
            agent_id=self._main_id(), prompt=prompt,
            direction={"id": MAIN_SUFFIX, "title": "orchestrator", "brief": ""},
            skills=[], parent_id=None, hub=self.hub, model_id=MAIN_MODEL_ID,
            hub_url=self.hub_url, gateway_url=self.gateway_url, log=self.log,
            max_seconds=remaining, launch_id=self.launch_id)
        self.log(f"[{agent.id}] spawning main agent model={MAIN_MODEL_ID} "
                 f"max_seconds={remaining}")
        if not agent.start():
            self.log(f"[{agent.id}] main agent start failed: {agent.stop_reason}")
            return None
        self.agents[agent.id] = agent
        self.hub.event("agent_spawned", agent_id=agent.id, payload={
            "direction": MAIN_SUFFIX, "skills": [],
            "model": MAIN_MODEL_ID, "role": "main"})
        self._persist_agents()
        self._start_supervise(agent)
        return agent

    def _ensure_main(self) -> None:
        """Respawn the main agent if it crashed or its sandbox died (<= once / 5 min)."""
        main = self.main_agent()
        if main is not None and main.state == "running":
            return
        if time.time() - self._last_main_spawn < MAIN_RESPAWN_SECONDS:
            return
        restarted = main is not None or bool(self.resume_id)
        self._last_main_spawn = time.time()
        self.log("main agent missing or not running — respawning")
        self._spawn_main(restarted=restarted)

    def _reply_main(self, main: core.Agent, text: str) -> None:
        self.log(f"[{main.id}] -> {text[:300]}")
        main.send({"cmd": "prompt", "message": text})

    def _tell_main(self, text: str) -> None:
        """Send to the main agent, buffering while it is missing or restarting."""
        main = self.main_agent()
        if main is None or main.state != "running":
            self._pending_to_main.append(text)
            self.log(f"main agent unavailable; buffered message ({len(self._pending_to_main)})")
            return
        while self._pending_to_main:
            self._reply_main(main, self._pending_to_main.pop(0))
        self._reply_main(main, text)

    def _ack(self, text: str) -> None:
        """A successful command: never its own SubQ turn, batched into the next
        [Reports] footer (or flushed as one message when it gets stale)."""
        self._acks.append((time.time(), text))
        self.log(f"[{self._main_id()}] ack: {text}")

    def _take_acks(self) -> str:
        if not self._acks:
            return ""
        texts = [text for _, text in self._acks]
        self._acks.clear()
        return "[Actions] " + "; ".join(texts)

    def _flush_stale_acks(self) -> None:
        if not self._acks or time.time() - self._acks[0][0] < ACK_FLUSH_SECONDS:
            return
        main = self.main_agent()
        if main is None or main.state != "running":
            return
        self._reply_main(main, self._take_acks() + "\n\n" + self._report_footer())

    # ---- per-agent records ----------------------------------------------

    def _on_settled(self, agent: core.Agent, record: dict) -> None:
        agent.turns += 1
        agent.turn_started_t = time.time()
        agent.wrap_nudged = False
        text = record.get("text", "")
        self._append_transcript(agent, {"t": core.iso_now(), "turn": agent.turns,
                                        "text": text, "idle": record.get("idle")})
        self._persist_session(agent)
        agent.last_text = text
        self.log(f"[{agent.id}] turn {agent.turns} settled ({len(text)} chars)")
        if agent.id == self._main_id():
            return  # it waits for the next report message
        if getattr(agent, "abort_requested", False):
            # Settle of the turn we aborted because it already reported: the
            # report was forwarded from the hub event, so pause quietly.
            agent.abort_requested = False
            self._pause_agent(agent, "reported")
            return
        if not agent.proc_running():
            agent.state = "done"
            return
        # The final text IS the report: pause, then forward it; the main agent decides.
        self._pause_agent(agent, "turn end")
        self._tell_main(f"- {self._label(agent.id)} report (turn end): "
                        f"{compact(text)[:REPORT_TEXT_CHARS]}\n\n{self._report_footer()}")

    def _check_watchdog(self, agent: core.Agent) -> None:
        if agent.id == self._main_id():
            return  # the main agent idles between reports by design
        if agent.state == "paused" or getattr(agent, "abort_requested", False):
            return  # paused agents are idle by design; an aborted turn is ending
        # No submit nagging in director mode: verification is the main agent's call.
        agent.submit_soft_steered = True
        agent.submit_hard_steered = True
        super()._check_watchdog(agent)

    def _retire(self, agent: core.Agent) -> None:
        if agent.state == "paused":
            self._persist_session(agent)
            self._persist_agents()
            self.log(f"[{agent.id}] paused; sandbox kept alive")
            return
        if getattr(agent, "retired", False):
            self._persist_agents()
            return
        super()._retire(agent)

    def _kill_agent(self, agent: core.Agent, reason: str) -> None:
        super()._kill_agent(agent, reason)
        self._persist_agents()

    # ---- pause / stop ---------------------------------------------------

    def _pause_agent(self, agent: core.Agent, reason: str) -> None:
        if agent.state == "paused":
            return
        agent.state = "paused"
        agent.paused_at = time.time()
        agent.pause_reason = reason
        self.log(f"[{agent.id}] paused ({reason})")
        self._persist_agents()

    def _drain_records(self, agent: core.Agent) -> int:
        dropped = 0
        while True:
            try:
                agent.records.get_nowait()
            except queue.Empty:
                return dropped
            dropped += 1

    def _stop_agent(self, agent: core.Agent, reason: str) -> None:
        """Retire an agent for good: save the session, terminate, agent_finished."""
        if self._superseded or self._lease_lost():
            return
        agent.stop_reason = reason
        agent.state = "stopped"
        agent.retired = True
        self.log(f"[{agent.id}] stopped: {reason}")
        self._persist_session(agent)
        self._persist_sandbox_fs(agent)
        if agent.sandbox:
            try:
                agent.sandbox.terminate(wait=True)
            except Exception:
                pass
        self.hub.event("agent_finished", agent_id=agent.id, payload={
            "state": "stopped", "reason": reason,
            "turns": agent.turns, "exit_code": agent.exit_code})
        self._persist_agents()

    def _check_pause_timeouts(self) -> None:
        now = time.time()
        for agent in self.agents.values():
            if agent.state == "running" and getattr(agent, "abort_requested", False) \
                    and now - getattr(agent, "abort_at", now) > ABORT_GRACE_SECONDS:
                self._drain_records(agent)
                self._pause_agent(agent, "report (abort grace elapsed)")
                continue
            if agent.state != "paused":
                continue
            paused_at = getattr(agent, "paused_at", 0) or now
            if now - paused_at < PAUSE_TIMEOUT_SECONDS:
                continue
            self._stop_agent(agent, f"pause timeout: no decision in {PAUSE_TIMEOUT_SECONDS}s")
            self._tell_main(f"- {self._label(agent.id)} was stopped automatically: no "
                            f"decision within {PAUSE_TIMEOUT_SECONDS}s while paused.")

    # ---- main agent commands -------------------------------------------

    def dedupe_state(self) -> dict:
        """Handled main-command / report keys for the resume snapshot."""
        return {
            "main_since": self._main_since,
            "main_seen": [list(key) for key in sorted(self._main_seen)[-DEDUPE_KEYS_LIMIT:]],
            "report_since": self._report_since,
            "report_seen": [list(key) for key in sorted(self._report_seen)[-DEDUPE_KEYS_LIMIT:]],
        }

    def restore_dedupe_state(self, data: dict) -> None:
        self._main_seen.update(tuple(key) for key in data.get("main_seen") or [])
        self._report_seen.update(tuple(key) for key in data.get("report_seen") or [])
        self._main_since = data.get("main_since") or self._main_since
        self._report_since = data.get("report_since") or self._report_since
        if self._main_since or self._report_since:
            self._main_init = True

    def review_state(self) -> dict:
        return {"last_review_at": self._last_review_at}

    def scout_state(self) -> dict:
        return {"last_scout_at": self._last_scout_at,
                "suggested": self._suggested_papers[-scout.SUGGESTED_KEEP:]}

    def restore_scout_state(self, data: dict) -> None:
        """Same cadence rule as the review: never double up after a resume."""
        self._suggested_papers = [str(item) for item in (data or {}).get("suggested") or []]
        last = float((data or {}).get("last_scout_at") or 0)
        if not last:
            return
        self._last_scout_at = last
        self._next_scout = max(time.time() + scout.FIRST_SCOUT_SECONDS,
                               last + scout.SCOUT_INTERVAL_SECONDS)

    def restore_review_state(self, data: dict) -> None:
        """A resume never doubles a review: next = 30 min after the last one,
        but at least FIRST_REVIEW_SECONDS after this process started."""
        last = float((data or {}).get("last_review_at") or 0)
        if not last:
            return
        self._last_review_at = last
        self._next_review = max(time.time() + reviewer.FIRST_REVIEW_SECONDS,
                                last + reviewer.REVIEW_INTERVAL_SECONDS)

    def _portfolio_activity(self, now: float) -> dict[str, tuple[str, float]]:
        seen = self._portfolio_seen.copy()
        for agent in self.agents.copy().values():
            if agent.id == self._main_id():
                continue
            family = agent.direction.get("family") or portfolio.UNKNOWN_FAMILY
            stamp = now if agent.state == "running" else getattr(agent, "last_running_at", 0)
            if stamp >= seen.get(agent.id, ("", 0))[1]:
                seen[agent.id] = family, stamp
        return seen

    def portfolio_state(self) -> dict:
        now = time.time()
        seen = self._portfolio_activity(now)
        return {"seen": {aid: seen[aid] for aid in portfolio.window_families(seen, now)},
                "dominant": self._portfolio_dominant}

    def _classify_families(self, directions: dict[str, dict]) -> dict[str, str]:
        known = {family for family, _ in self._portfolio_seen.values()}
        known.update(a.direction.get("family") for a in self.agents.copy().values())
        known.update(m.get("direction", {}).get("family")
                     for m in self._resume_live + self._resume_terminal)
        known.update(d.get("family") for d in directions.values())
        items = [(aid, d.get("title") or aid, d.get("brief") or "")
                 for aid, d in directions.items() if not d.get("family")]
        return reviewer.classify_families(
            items, sorted(known - {None, "", portfolio.UNKNOWN_FAMILY}), log=self.log)

    def _portfolio_event(self, family: str, share: float, *, overridden: bool,
                         agent_id: str = "") -> None:
        self.hub.event("portfolio", agent_id=agent_id or self._main_id(), payload={
            "family": family, "share": share, "overridden": overridden,
            "over_target": share > portfolio.TARGET_SHARE})

    def _portfolio_counts(self) -> dict[str, int]:
        now = time.time()
        seen = portfolio.window_families(self._portfolio_activity(now), now)
        return portfolio.counts_by_family(seen.values())

    def _check_portfolio(self) -> tuple[dict[str, int], str | None]:
        counts = self._portfolio_counts()
        dominant = portfolio.over_target(counts)
        previous = self._portfolio_dominant
        if dominant == previous:
            return counts, dominant
        self._portfolio_dominant = dominant
        if previous:
            self._portfolio_event(previous, portfolio.share(counts, previous), overridden=False)
        if dominant:
            share = portfolio.share(counts, dominant)
            self._portfolio_event(dominant, share, overridden=False)
            self._tell_main(portfolio.footer_line(counts) + "\n" + self._portfolio_instruction(dominant))
        return counts, dominant

    def _portfolio_instruction(self, family: str) -> str:
        return (f"Your next spawn must use a different family from {family}. "
                "Set its approach with `zs spawn --family <slug>`.")

    def _restore_snapshot_state(self) -> None:
        """Read the FINAL snapshot after the handoff: the previous process may have
        saved handled keys while we were starting up."""
        snapshot = resume._load_snapshot(self) or {}
        dedupe = snapshot.get("dedupe") or {}
        if dedupe:
            self.restore_dedupe_state(dedupe)
            self.log(f"resume dedupe: {len(self._main_seen)} main command(s), "
                     f"{len(self._report_seen)} report(s) already handled")
        self.restore_review_state(snapshot.get("review") or {})
        self.restore_scout_state(snapshot.get("scout") or {})
        state = snapshot.get("portfolio") or {}
        self._portfolio_seen = {aid: (family, stamp)
                                for aid, (family, stamp) in (state.get("seen") or {}).items()}
        self._portfolio_dominant = state.get("dominant")

    def _since(self, last: str | None, first_poll: bool) -> str | None:
        """Hub `since` is exclusive: overlap + key dedupe never drops same-second events.
        On the first poll of a resumed process, old events are already handled."""
        if last:
            stamp = epoch_of(last)
            return iso(stamp - REPORT_OVERLAP_SECONDS) if stamp else last
        if first_poll and self.resume_id:
            return iso(self._proc_started_at)
        return None

    def _execute_main_commands(self) -> None:
        main = self.main_agent()
        if main is None or main.state != "running":
            return
        since = self._since(self._main_since, not self._main_init)
        newest = self._main_since
        handled = False
        for kind in MAIN_COMMAND_KINDS:
            for event in self.hub.events(kind=kind, limit=0, since=since):
                stamp = str(event.get("t") or "")
                if newest is None or stamp > newest:
                    newest = stamp
                key = event_key(event)
                if key in self._main_seen:
                    continue
                self._main_seen.add(key)
                if event.get("agent_id") != main.id:
                    continue
                handled = True
                self._handle_main_command(main, kind, event.get("payload") or {})
        self._main_since = newest
        self._main_init = True
        if handled:
            self._persist_agents()  # persist handled keys before a resume can replay them

    def _handle_main_command(self, main: core.Agent, kind: str, payload: dict) -> None:
        if kind == "main_spawn":
            self._main_spawn_command(main, payload)
            return
        if kind == "main_continue":
            self._main_continue_command(main, payload)
            return
        if kind == "main_steer":
            self._main_steer_command(main, payload)
            return
        if kind == "main_stop":
            self._main_stop_command(main, payload)
            return
        if kind == "main_kill":
            self._main_kill_command(main, payload)
            return
        if kind == "main_verify":
            self._main_verify_command(main, payload)

    def _main_spawn_command(self, main: core.Agent, payload: dict) -> None:
        title = str(payload.get("title") or "untitled")
        brief = str(payload.get("brief") or "")
        occupied = self._subagents()  # running + paused hold a slot
        if len(occupied) >= self.population_size:
            self._reply_main(main, (
                f"Spawn refused: {len(occupied)}/{self.population_size} sub-agent slots "
                f"are taken ({len(self._running_subagents())} running, "
                f"{len(self._paused_subagents())} paused). Stop or kill one, or continue "
                f"a paused agent instead."))
            return
        agent_id = self.new_agent_id()
        model = str(payload.get("model") or "")
        if model not in self.model_ids:
            model = self.model_ids[self.seq % len(self.model_ids)] if self.model_ids else ""
        direction = {"id": resume.direction_slug(title), "title": title, "brief": brief,
                     "family": portfolio.normalize_family(payload.get("family"))}
        if not direction["family"]:
            direction["family"] = self._classify_families({agent_id: direction})[agent_id]
        prompt = briefs.format_subagent_prompt(
            agent_id=agent_id, direction=direction, problem=self.problem,
            deadline=self._deadline_text())
        agent = core.Agent(
            agent_id=agent_id, prompt=prompt,
            direction=direction, skills=[], parent_id=None, hub=self.hub,
            model_id=model, hub_url=self.hub_url, gateway_url=self.gateway_url,
            log=self.log, max_seconds=self.agent_max_seconds,
            launch_id=self.launch_id)
        self.log(f"[{agent.id}] main-agent spawn dir={direction['id']} model={model}")
        if not agent.start():
            self._reply_main(main, f"Spawn failed for {agent_id}: "
                                   f"{agent.stop_reason[:300]}")
            return
        counts, dominant = self._check_portfolio()
        self.agents[agent.id] = agent
        family = direction["family"]
        self.hub.event("agent_spawned", agent_id=agent.id, parent_id=None, payload={
            "direction": direction["id"], "skills": [], "model": model, "family": family})
        ack = f"Spawned {agent_id} (model {model}) on '{title}' [family: {family}]"
        if family == dominant:
            share = portfolio.share(counts, family)
            self.log(f"[{agent.id}] portfolio override: {family} was at {share:.0%}")
            self._portfolio_event(family, share, overridden=True, agent_id=agent.id)
            ack += ". Append a one-line justification to main_notes.md for this portfolio override."
        self._check_portfolio()
        self._persist_agents()
        self._start_supervise(agent)
        self._ack(ack)

    def _main_continue_command(self, main: core.Agent, payload: dict) -> None:
        agent_id = str(payload.get("agent_id") or "")
        message = str(payload.get("message") or "")
        agent = self.agents.get(agent_id)
        if agent is None or agent.state != "paused":
            state = agent.state if agent else "unknown"
            self._reply_main(main, f"Continue failed: {agent_id} is not paused ({state}).")
            return
        if not message:
            self._reply_main(main, "Continue failed: --message is required.")
            return
        self._drain_records(agent)  # stale records of the aborted turn
        # Pi exits when its turn ends: a paused sandbox may hold no live process.
        # Relaunch on the saved session BEFORE the state flips back to running,
        # so the old watchdog cannot see a dead proc and retire the sandbox.
        if not agent.proc_running() and not agent.relaunch(agent.saved_session()):
            self._reply_main(main, (
                f"Continue failed for {agent_id}: could not relaunch Pi in its "
                f"sandbox. Use `zs stop --agent {agent_id} --reason ..` and spawn a "
                f"fresh agent instead."))
            return
        if not agent.send({"cmd": "prompt", "message": message}):
            self._reply_main(main, (
                f"Continue failed for {agent_id}: the sandbox is not accepting "
                f"input. Use `zs stop --agent {agent_id} --reason ..` and spawn a "
                f"fresh agent instead."))
            return
        agent.state = "running"
        agent.paused_at = 0
        agent.pause_reason = ""
        agent.abort_requested = False
        if getattr(agent, "supervised", False):
            agent.resupervise = True  # the winding-down thread restarts supervision
        else:
            self._start_supervise(agent)
        self._persist_agents()
        self._ack(f"Continued {agent_id}")

    def _main_steer_command(self, main: core.Agent, payload: dict) -> None:
        agent_id = str(payload.get("agent_id") or "")
        message = str(payload.get("message") or "")
        agent = self.agents.get(agent_id)
        if agent is None or agent.state != "running":
            hint = " It is paused: use `zs continue --agent .. --message ..`." \
                if agent is not None and agent.state == "paused" else ""
            self._reply_main(main, f"Steer failed: no running agent {agent_id}.{hint}")
            return
        agent.send({"cmd": "steer", "message": "[Orchestrator] " + message})
        self.hub.event("nudge", agent_id=agent.id,
                       payload={"by": "main_agent", "message": message[:300]})
        self._ack(f"Steered {agent_id}")

    def _main_stop_command(self, main: core.Agent, payload: dict) -> None:
        agent_id = str(payload.get("agent_id") or "")
        reason = str(payload.get("reason") or "stopped by main agent")
        if agent_id == main.id:
            self._reply_main(main, "Stop refused: the main agent runs until the launch deadline.")
            return
        agent = self.agents.get(agent_id)
        if agent is None or agent.state not in ACTIVE_STATES:
            state = agent.state if agent else "unknown"
            self._reply_main(main, f"Stop failed: {agent_id} is not active ({state}).")
            return
        self._stop_agent(agent, f"main agent: {reason}")
        self._ack(f"Stopped {agent_id}: {reason}")

    def _main_kill_command(self, main: core.Agent, payload: dict) -> None:
        agent_id = str(payload.get("agent_id") or "")
        reason = str(payload.get("reason") or "killed by main agent")
        if agent_id == main.id:
            self._reply_main(main, "Kill refused: the main agent runs until the launch deadline.")
            return
        agent = self.agents.get(agent_id)
        if agent is None or agent.state not in ACTIVE_STATES:
            self._reply_main(main, f"Kill failed: no active agent {agent_id}.")
            return
        self._kill_agent(agent, f"main agent: {reason}")
        self._ack(f"Killed {agent_id}: {reason}")

    def _main_verify_command(self, main: core.Agent, payload: dict) -> None:
        agent_id = str(payload.get("agent_id") or "")
        exp_id = str(payload.get("exp_id") or "")
        if not agent_id or not exp_id:
            self._reply_main(main, "Verify failed: --agent and --exp-id are required.")
            return

        def dispatch() -> None:
            try:
                verifier = modal.Function.from_name("zerosearch-verifier", "verify")
                call = verifier.spawn(agent_id, exp_id, judge="glm")
            except Exception as error:
                self._reply_main(main, f"Verification dispatch failed for {exp_id}: {error}")
                return
            self._ack(f"Verification queued for {exp_id}: {call.object_id}")

        threading.Thread(target=dispatch, daemon=True).start()

    # ---- reports -> main agent -----------------------------------------

    def _label(self, agent_id: str) -> str:
        prefix = f"{self.launch_id}-"
        return agent_id[len(prefix):] if agent_id.startswith(prefix) else agent_id

    def _report_detail(self, kind: str, agent_id: str, payload: dict) -> str:
        detail = ""
        for field in ("title", "summary", "text"):
            if payload.get(field):
                detail = str(payload[field])
                break
        if kind == "agent_finished":
            last = getattr(self.agents.get(agent_id), "last_text", "")
            if last:
                suffix = f"last: {last[-REPORT_TEXT_CHARS:]}"
                detail = f"{detail} | {suffix}" if detail else suffix
        if not detail:
            detail = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return " ".join(detail.split())[:REPORT_TEXT_CHARS]

    def _report_line(self, kind: str, agent_id: str, payload: dict) -> str:
        if kind == "finding" and payload.get("kind") in SKIPPED_FINDING_KINDS:
            return ""
        return f"- {self._label(agent_id)} {kind}: {self._report_detail(kind, agent_id, payload)}"

    def _report_footer(self) -> str:
        """Paused agents + the choices the main agent has, and the run status."""
        paused = [a.id for a in self._paused_subagents()]
        lines = []
        actions = self._take_acks()
        if actions:
            lines.append(actions)
        if paused:
            lines.append("[Paused] " + ", ".join(paused))
            lines.append("[Choices] zs continue --agent <id> --message <m> (keep its context) "
                         "| zs stop --agent <id> --reason <r> (retire it) | "
                         "zs spawn --title .. --brief .. (fresh direction)")
        counts = self._portfolio_counts()
        dominant = portfolio.over_target(counts)
        lines.extend([self._status_footer(), portfolio.footer_line(counts)])
        if dominant:
            lines.append(self._portfolio_instruction(dominant))
        return "\n".join(lines)

    def _status_footer(self) -> str:
        running = [a.id for a in self._running_subagents()]
        paused = [a.id for a in self._paused_subagents()]
        free = max(0, self.population_size - len(running) - len(paused))
        hours = max(0.0, (self.deadline - time.time()) / 3600)
        active_directions = reviewer.portfolio([
            {"id": a.id, "title": (a.direction or {}).get("title") or a.id}
            for a in self._subagents()])
        trend = self._last_review_trend or "n/a"
        return (f"[Status] running: {', '.join(running) or 'none'} | "
                f"paused: {', '.join(paused) or 'none'} | free slots: {free} | "
                f"Portfolio: {active_directions} | best metric trend: {trend} | "
                f"{hours:.1f}h to deadline")

    def _handle_report_event(self, agent_id: str) -> None:
        """`zs report` ends the agent's work: abort the turn, then pause."""
        agent = self.agents.get(agent_id)
        if agent is None or agent.state != "running":
            return
        if getattr(agent, "abort_requested", False):
            return
        agent.abort_requested = True
        agent.abort_at = time.time()
        agent.send({"cmd": "abort"})
        self.log(f"[{agent.id}] reported from inside a turn — aborting, will pause")

    def _forward_reports(self) -> None:
        main = self.main_agent()
        if main is None or main.state != "running":
            return
        since = self._since(self._report_since, True)
        lines = []
        newest = self._report_since
        seen_new = False
        for kind in REPORT_KINDS:
            for event in self.hub.events(kind=kind, limit=0, since=since):
                agent_id = str(event.get("agent_id") or "")
                if not agent_id.startswith(f"{self.launch_id}-") or agent_id == main.id:
                    continue
                stamp = str(event.get("t") or "")
                if newest is None or stamp > newest:
                    newest = stamp
                key = event_key(event)
                if key in self._report_seen:
                    continue
                self._report_seen.add(key)
                seen_new = True
                if kind == "report":
                    self._handle_report_event(agent_id)
                line = self._report_line(kind, agent_id, event.get("payload") or {})
                if line:
                    lines.append(line)
        self._report_since = newest
        if seen_new:
            self._persist_agents()  # never re-forward these on resume
        if not lines:
            return
        self._reply_main(main, "[Reports]\n" + "\n".join(lines) + "\n\n" + self._report_footer())

    # ---- fresh-eyes review ----------------------------------------------

    def _maybe_start_review(self) -> None:
        if time.time() < self._next_review:
            return
        if self._review_thread is not None and self._review_thread.is_alive():
            return
        self._next_review = time.time() + reviewer.REVIEW_INTERVAL_SECONDS
        self._review_thread = threading.Thread(
            target=self._guarded("fresh-eyes review", self._run_review), daemon=True)
        self._review_thread.start()

    def _review_input(self) -> str:
        running = [{"id": a.id, "title": (a.direction or {}).get("title") or a.id}
                   for a in self._subagents()]
        return reviewer.build_review_input(
            self.launch_id,
            reviewer.read_main_notes(self.launch_id, core.RUNS_DIR),
            reviewer.collect_findings(self.hub, self.launch_id),
            running)

    def _run_review(self) -> None:
        """One short-lived LLM call; never blocks the loop, never raises."""
        try:
            input_text = self._review_input()
        except Exception as error:
            self.log(f"fresh-eyes review skipped: could not build input ({error})")
            return
        reply = reviewer.call_reviewer(input_text, log=self.log)
        if not reply:
            self.log("fresh-eyes review skipped: reviewer call failed")
            return
        self._last_review_at = time.time()
        self._last_review_text = reply
        self._last_review_trend = reviewer.metric_trend(reply)
        self.hub.event("review", agent_id=self._main_id(), payload={"text": reply})
        self._tell_main("[Fresh-eyes review] " + reply)
        self.log(f"fresh-eyes review delivered ({len(reply)} chars)")

    # ---- literature scout -----------------------------------------------

    def _maybe_start_scout(self) -> None:
        if time.time() < self._next_scout:
            return
        if self._scout_thread is not None and self._scout_thread.is_alive():
            return
        self._next_scout = time.time() + scout.SCOUT_INTERVAL_SECONDS
        self._scout_thread = threading.Thread(
            target=self._guarded("literature scout", self._run_scout), daemon=True)
        self._scout_thread.start()

    def _run_scout(self) -> None:
        """Queries -> arXiv/Semantic Scholar -> pick. Never blocks, never raises."""
        try:
            notes = reviewer.read_main_notes(self.launch_id, core.RUNS_DIR)
            result = scout.run_scout(self._last_review_text, notes,
                                     set(self._suggested_papers))
        except Exception as error:
            self.log(f"literature scout skipped: {type(error).__name__}: {error}")
            return
        if not result.get("text"):
            self.log(f"literature scout skipped: no result (queries={result.get('queries')}, "
                     f"papers={result.get('papers')})")
            return
        self._last_scout_at = time.time()
        self._suggested_papers.extend(result.get("suggested") or [])
        self.hub.event("literature", agent_id=self._main_id(), payload={
            "text": result["text"], "urls": result.get("urls") or [],
            "queries": result.get("queries") or []})
        self._tell_main("[Literature scout] " + result["text"])
        self.log(f"literature scout delivered ({result.get('papers')} papers, "
                 f"{len(result.get('queries') or [])} queries)")

    # ---- operator steer ------------------------------------------------

    def _poll_operator_steer(self) -> None:
        super()._poll_operator_steer()
        queued = list(self._main_steer)
        self._main_steer.clear()
        main = self.main_agent()
        if main is None:
            self._main_steer.extend(queued)
            return
        for message in queued:
            self._reply_main(main, f"[Operator] {message}")

    # ---- main loop ------------------------------------------------------

    def _launch_record(self) -> dict:
        return {
            "deadline": self.deadline,
            "global_budget_cap": self.global_budget_cap,
            "population": self.population_size,
            "model_ids": self.model_ids, "agent_max_seconds": self.agent_max_seconds,
            "budget_cap": self.budget_cap, "started_at": self.started_at,
            "mode": "director",
        }

    def _adopt_resumed(self) -> None:
        adopted = resume.adopt_all(self)
        self._backfill_portfolio(adopted)
        for agent in adopted:
            if agent.state == "paused":
                continue  # keep it paused: it waits for the main agent's decision
            self._start_supervise(agent)
        self.log(f"adopted {len(adopted)}/{len(self._resume_live)} live agents "
                 f"({len([a for a in adopted if a.state == 'paused'])} paused)")

    def _backfill_portfolio(self, adopted: list[core.Agent]) -> None:
        now = time.time()
        recent = {}
        for meta in self._resume_live + self._resume_terminal:
            aid = meta["id"]
            if aid == self._main_id() or aid in self.agents:
                continue
            stamp = (meta.get("last_running_at") or meta.get("paused_at")
                     or meta.get("finished_at") or meta.get("started_at"))
            if stamp and now - portfolio.WINDOW_SECONDS <= stamp <= now:
                recent[aid] = (meta["direction"], stamp)
        directions = {aid: d for aid, (d, _) in recent.items()}
        directions.update({a.id: a.direction for a in adopted if a.id != self._main_id()})
        for aid, family in self._classify_families(directions).items():
            directions[aid]["family"] = family
            self.hub.event("agent_family", agent_id=aid, payload={"family": family})
        for aid, (direction, stamp) in recent.items():
            previous_stamp = self._portfolio_seen.get(aid, ("", 0))[1]
            if stamp >= previous_stamp:
                self._portfolio_seen[aid] = direction["family"], stamp
        self._check_portfolio()
        self._persist_agents()

    def _tick(self) -> bool:
        """One decision tick. Returns False when the loop must stop."""
        if self._lease_lost():
            self.log("orchestrator lease superseded — yielding")
            self._yield_lease()
            return False
        if self.hub.killswitch():
            self.log("killswitch ON — shutting down population")
            return False
        self._ensure_main()
        self._check_pause_timeouts()
        previous = self._portfolio_dominant
        self._check_portfolio()
        if previous != self._portfolio_dominant:
            self._persist_agents()
        self._poll_operator_steer()
        self._execute_main_commands()
        self._forward_reports()
        self._flush_stale_acks()
        self._maybe_start_review()
        self._maybe_start_scout()
        return True

    def run(self) -> int:
        """Run the director loop; the log commit thread and queued hub lines
        are always flushed on the way out (shutdown, yield, or deadline)."""
        self._start_commit_thread()
        try:
            return self._run()
        finally:
            self._shutdown_logs()

    def _run(self) -> int:
        self.log(f"director orchestrator start: pop={self.population_size} "
                 f"hub={self.hub_url or 'NONE'} gateway={self.gateway_url or 'NONE'} "
                 f"deadline={time.strftime('%H:%M', time.gmtime(self.deadline))}Z "
                 f"dry_run={self.dry_run} resume={self.resume_id or 'no'}")
        if self.resume_id:
            self.log(resume.reconstruct(self))
            if self.dry_run:
                self._log_adoption_plan()
                return 0
            if self.deadline <= time.time():
                self.log("resume aborted: original launch deadline already passed")
                return 1
        if self.dry_run:
            self.log("[dry-run] main prompt:\n" + briefs.format_main_prompt(
                launch_id=self.launch_id, problem=self.problem,
                deadline=self._deadline_text(), population=self.population_size,
                model_ids=self.model_ids))
            return 0
        if self.hub.killswitch():
            self.log("killswitch ON — launch skipped")
            return 1
        state = modal.Dict.from_name("zerosearch-hub-state")
        self._state_dict = state
        if not self.resume_id:
            state["budget_cap_usd"] = self.budget_cap  # informational only
        launch_record = self._launch_record()
        if self.resume_id:
            try:
                launch_record = {**(state.get(f"launch:{self.launch_id}") or {}),
                                 **launch_record, "resumed_at": time.time()}
            except Exception:
                pass
        state[f"launch:{self.launch_id}"] = launch_record
        if not self._take_lease(state):
            return 1
        self._wait_for_handoff(state)
        if self.resume_id:
            self._restore_snapshot_state()  # after the handoff: the old process's final snapshot

        if self.resume_id:
            self._adopt_resumed()
        self._ensure_main()

        last_tick = 0.0
        while time.time() < self.deadline:
            if time.time() - last_tick < MAIN_TICK_SECONDS:
                time.sleep(1)
                continue
            last_tick = time.time()
            if not self._tick():
                break

        if self._superseded:
            self.log("orchestrator yielding; agents left running for adoption")
            return 0
        for agent in list(self.agents.values()):
            if agent.state in ACTIVE_STATES:
                self._kill_agent(agent, "orchestrator shutdown / deadline")
        self.log("orchestrator exiting; all agents stopped")
        return 0
