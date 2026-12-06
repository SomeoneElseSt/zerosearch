"""zerosearch-hub: the event log + shared state service.

One ASGI function on one container (single writer):
  - Volume `zerosearch-hub` at /hub: append-only `events.jsonl` + `archive.jsonl`
  - modal.Dict `zerosearch-hub-state`: killswitch, agents, spend, candidates,
    archive index, champion, hub_url

Auth: every route except `/` needs header `X-Zerosearch-Token` == the value in
Modal Secret `zerosearch-token` (env var ZEROSEARCH_TOKEN).

Deploy:  cd hub && uv run --with modal modal deploy app.py
"""

import modal

APP_NAME = "zerosearch-hub"
HUB_VOLUME_NAME = "zerosearch-hub"
STATE_DICT_NAME = "zerosearch-hub-state"
HUB_MOUNT = "/hub"
EVENTS_FILE = "events.jsonl"
ARCHIVE_FILE = "archive.jsonl"
DEFAULT_BUDGET_CAP_USD = 30.0
EVENT_LIMIT_DEFAULT = 1000
EVENT_LIMIT_MAX = 20_000
ELO_START = 1500.0
ELO_K = 32.0
NEAR_DUP_THRESHOLD = 0.6
VERIFY_INTERVAL_SECONDS = 20
# spawned by hand at 06:14Z before every submission was verified
MANUALLY_VERIFIED_SUFFIXES = ("-a0-g0-025-splat-v3", "-a2-g0-030-seqdens-v2")
MAX_DISPATCH_ATTEMPTS = 3

COMMIT_INTERVAL_S = 3
AGENTS_CACHE_S = 3

app = modal.App(APP_NAME)
hub_volume = modal.Volume.from_name(HUB_VOLUME_NAME, create_if_missing=True, version=2)
runs_volume = modal.Volume.from_name("zerosearch-runs", create_if_missing=True, version=2)
state = modal.Dict.from_name(STATE_DICT_NAME, create_if_missing=True)

hub_image = modal.Image.debian_slim(python_version="3.12").uv_pip_install("fastapi[standard]")


@app.function(
    image=hub_image,
    volumes={
        HUB_MOUNT: hub_volume,
        "/runs": runs_volume.with_mount_options(read_only=True),
    },
    secrets=[modal.Secret.from_name("zerosearch-token")],
    scaledown_window=300,
    max_containers=1,
)
@modal.concurrent(max_inputs=64)
@modal.asgi_app()
def api():
    import asyncio
    import json
    import math
    import os
    import re
    import time
    from datetime import datetime, timezone

    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    TOKEN = os.environ.get("ZEROSEARCH_TOKEN", "")
    events_path = f"{HUB_MOUNT}/{EVENTS_FILE}"
    archive_path = f"{HUB_MOUNT}/{ARCHIVE_FILE}"
    server_path = f"{HUB_MOUNT}/server.jsonl"
    lock = asyncio.Lock()

    # Volume commits are slow and were done inline under the lock on every event
    # POST, so writes queued and a failed commit became a 500 (lost event).
    # Writers now mark the volume dirty; one background thread commits it.
    import threading
    commit_state = {"dirty": False}

    def request_commit() -> None:
        commit_state["dirty"] = True

    def _committer() -> None:
        while True:
            time.sleep(COMMIT_INTERVAL_S)
            if not commit_state["dirty"]:
                continue
            commit_state["dirty"] = False
            try:
                hub_volume.commit()
            except Exception as error:
                commit_state["dirty"] = True
                print(f"hub volume commit failed, will retry: {error}", flush=True)

    threading.Thread(target=_committer, daemon=True).start()
    api = FastAPI(title=APP_NAME)

    def slog(kind: str, commit: bool | None = None, **fields) -> None:
        """Append-only log of the hub's own actions: requests, dispatch
        decisions, dedup rejections, errors. Everything the hub does that is
        not itself a client event lands here."""
        try:
            with open(server_path, "a") as f:
                f.write(json.dumps({"t": now(), "kind": kind, **fields}, separators=(",", ":")) + "\n")
            # Non-request entries commit eagerly; request access lines at most
            # every 10s so polling loops don't hammer the volume.
            slog.last_commit = getattr(slog, "last_commit", 0.0)
            if commit is None:
                commit = kind != "request"
            if commit or time.time() - slog.last_commit > 10:
                request_commit()
                slog.last_commit = time.time()
        except Exception:
            pass

    def _tee_stdio() -> None:
        """Mirror container stdout/stderr into /hub/stdout.log — modal app
        logs are the only other copy and they die with the app."""
        import sys
        try:
            fh = open(f"{HUB_MOUNT}/stdout.log", "a", buffering=1)
        except Exception:
            return

        class _Tee:
            def __init__(self, orig):
                self.orig = orig
                self.last = 0.0

            def write(self, s):
                try:
                    fh.write(s)
                    if time.time() - self.last > 30:
                        request_commit()
                        self.last = time.time()
                except Exception:
                    pass
                return self.orig.write(s)

            def flush(self):
                try:
                    fh.flush()
                except Exception:
                    pass
                return self.orig.flush()

        sys.stdout = _Tee(sys.stdout)
        sys.stderr = _Tee(sys.stderr)

    _tee_stdio()

    def now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def sget(key, default):
        try:
            return state[key] if key in state else default
        except Exception:
            return default

    def sset(key, value):
        state[key] = value

    def cap() -> float:
        return float(sget("budget_cap_usd", DEFAULT_BUDGET_CAP_USD))

    def words(text) -> set:
        return set(re.findall(r"[a-z0-9]+", str(text or "").lower()))

    def jaccard(a: set, b: set) -> float:
        if not a or not b:
            return 0.0
        return len(a & b) / len(a | b)

    def apply_event(ev: dict) -> dict | None:
        """Fold an event into derived Dict state. Runs under `lock`."""
        kind = ev.get("kind")
        agent = ev.get("agent_id")
        p = ev.get("payload") or {}

        if kind == "agent_spawned" and agent:
            agents = dict(sget("agents", {}))
            rec = dict(agents.get(agent, {}))
            rec.update(
                {
                    "agent_id": agent,
                    "parent_id": ev.get("parent_id"),
                    "status": "running",
                    "t_spawned": ev["t"],
                    "t_updated": ev["t"],
                }
            )
            for k in ("island", "skills", "model", "task"):
                if p.get(k) is not None:
                    rec[k] = p[k]
            agents[agent] = rec
            sset("agents", agents)

        elif kind in ("agent_finished", "agent_killed") and agent:
            agents = dict(sget("agents", {}))
            rec = dict(agents.get(agent, {"agent_id": agent}))
            rec["status"] = "finished" if kind == "agent_finished" else "killed"
            rec["t_updated"] = ev["t"]
            agents[agent] = rec
            sset("agents", agents)

        elif kind == "experiment_finished" and agent:
            cost = ev.get("cost_usd") or p.get("cost_usd") or 0.0
            spend = dict(sget("spend", {}))
            spend[agent] = round(spend.get(agent, 0.0) + float(cost), 6)
            sset("spend", spend)

        elif kind == "candidate_submitted":
            exp = p.get("exp_id")
            if exp:
                cands = dict(sget("candidates", {}))
                rec = dict(cands.get(exp, {"rating": ELO_START}))
                fraction = p.get("registered_fraction")
                if not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not 0 <= fraction <= 1:
                    fraction = 0.0
                rec.update(
                    {
                        "exp_id": exp,
                        "agent_id": agent,
                        "t_submitted": ev["t"],
                        "title": p.get("title"),
                        "registered_fraction": fraction,
                    }
                )
                cands[exp] = rec
                sset("candidates", cands)
                queue = sget("verification", {})
                jobs = queue.setdefault("jobs", {})
                owner = queue.get("agents", {}).get(agent)
                if exp not in jobs and not rec.get("t_verdict"):
                    job = {"exp_id": exp, "agent_id": agent, "status": "queued", "attempts": 0}
                    jobs[exp] = job
                    sset("verification", queue)

        elif kind == "verdict":
            exp = p.get("exp_id")
            if not exp:
                return
            cands = dict(sget("candidates", {}))
            rec = dict(cands.get(exp, {"rating": ELO_START}))
            rec.update(
                {
                    "exp_id": exp,
                    "agent_id": agent,
                    "pass": p.get("pass"),
                    "beats_champion": p.get("beats_champion"),
                    "t_verdict": ev["t"],
                }
            )
            champ = sget("champion", None)
            beats = p.get("beats_champion")
            if champ and champ != exp and beats is not None:
                champ_rec = dict(cands.get(champ, {"exp_id": champ, "rating": ELO_START}))
                er = float(rec.get("rating", ELO_START))
                cr = float(champ_rec.get("rating", ELO_START))
                expected = 1.0 / (1.0 + 10 ** ((cr - er) / 400.0))
                score = 1.0 if beats else 0.0
                rec["rating"] = round(er + ELO_K * (score - expected), 2)
                champ_rec["rating"] = round(cr + ELO_K * ((1.0 - score) - (1.0 - expected)), 2)
                cands[champ] = champ_rec
            cands[exp] = rec
            sset("candidates", cands)
            queue = sget("verification", {})
            job = queue.get("jobs", {}).get(exp)
            if job:
                job.update(status="done", outcome="verdict")
                sset("verification", queue)
            return {"rating": rec.get("rating")}

        elif kind == "promoted":
            exp = p.get("exp_id")
            if exp:
                sset("champion", exp)
                cands = dict(sget("candidates", {}))
                rec = dict(cands.get(exp, {"rating": ELO_START}))
                rec.update({"exp_id": exp, "agent_id": agent, "pass": True, "promoted": True})
                cands[exp] = rec
                sset("candidates", cands)

        elif kind == "killswitch" and p.get("on") is True:
            sset("killswitch", True)

    @api.middleware("http")
    async def auth(request: Request, call_next):
        if request.url.path in ("/", "/health"):
            return await call_next(request)
        if not TOKEN or request.headers.get("x-zerosearch-token") != TOKEN:
            return JSONResponse({"error": "missing or bad X-Zerosearch-Token"}, status_code=401)
        return await call_next(request)

    @api.middleware("http")
    async def access_log(request: Request, call_next):
        started = time.time()
        try:
            response = await call_next(request)
        except Exception as exc:
            slog("request", method=request.method, path=request.url.path,
                 status=500, ms=int((time.time() - started) * 1000),
                 error=str(exc)[:300], commit=True)
            raise
        slog("request", method=request.method, path=request.url.path,
             status=response.status_code,
             ms=int((time.time() - started) * 1000))
        return response

    @api.get("/")
    def root():
        return {"ok": True, "service": APP_NAME}

    @api.post("/events")
    async def post_event(request: Request):
        ev = await request.json()
        if not isinstance(ev, dict) or not ev.get("kind"):
            raise HTTPException(400, "event must be an object with a 'kind'")
        ev = {**ev, "t": now()}
        async with lock:
            payload = ev.get("payload") or {}
            exp = payload.get("exp_id")
            if ev["kind"] in ("candidate_submitted", "verdict", "promoted") and exp:
                existing = sget("candidates", {}).get(exp, {})
                if existing.get("agent_id") not in (None, ev.get("agent_id")):
                    slog("event_rejected", reason="agent_conflict", event_kind=ev["kind"],
                         exp_id=exp, poster=ev.get("agent_id"),
                         owner=existing.get("agent_id"))
                    return JSONResponse({"error": "experiment belongs to another agent"}, status_code=409)
                if ev["kind"] == "verdict" and existing.get("t_verdict"):
                    slog("event_deduped", event_kind="verdict", exp_id=exp,
                         agent_id=ev.get("agent_id"))
                    return {"ok": True, "duplicate": True, "derived_rating": existing.get("rating")}
                if ev["kind"] == "promoted" and existing.get("promoted"):
                    slog("event_deduped", event_kind="promoted", exp_id=exp,
                         agent_id=ev.get("agent_id"))
                    return {"ok": True, "duplicate": True}
            try:
                derived = apply_event(ev) or {}
            except Exception as exc:  # never lose the raw event over derived state
                slog("apply_event_error", event_kind=ev.get("kind"),
                     agent_id=ev.get("agent_id"), error=str(exc)[:500])
                print(f"apply_event failed for kind={ev.get('kind')}: {exc}", flush=True)
                derived = {}
            if derived:
                ev["payload"] = {**(ev.get("payload") or {}), **derived}
            with open(events_path, "a") as f:
                f.write(json.dumps(ev, separators=(",", ":")) + "\n")
            request_commit()
        return {"ok": True, "t": ev["t"], **{f"derived_{k}": v for k, v in derived.items()}}

    @api.post("/verification/claim")
    async def claim_verification(request: Request):
        launch_id = (await request.json()).get("launch_id", "")
        if not isinstance(launch_id, str) or not re.fullmatch(r"[a-f0-9]{32}", launch_id):
            return JSONResponse({"error": "invalid launch id"}, status_code=400)
        async with lock:
            if sget("killswitch", False):
                return {"job": None}
            queue = sget("verification", {})
            current = time.time()
            if current - queue.get("last_dispatch", 0) < VERIFY_INTERVAL_SECONDS:
                return {"job": None}
            jobs = queue.setdefault("jobs", {})
            owners = queue.setdefault("agents", {})
            for exp_key, old in jobs.items():  # every submission is verified now; revive old supersedes
                if exp_key.endswith(MANUALLY_VERIFIED_SUFFIXES):
                    continue
                if old.get("outcome") == "superseded" and old.get("status") == "done" and not old.get("call_id"):
                    old.update(status="queued", outcome=None)
            eligible = []
            for exp, candidate in sget("candidates", {}).items():
                agent = candidate.get("agent_id") or ""
                if not agent.startswith(f"{launch_id}-") or not exp.startswith(f"{agent}-"):
                    continue
                if candidate.get("t_verdict") or not candidate.get("t_submitted"):
                    continue
                job = jobs.get(exp, {})
                if job.get("status") in ("running", "done"):
                    continue
                if job.get("attempts") and not job.get("retryable"):
                    continue
                if job.get("attempts", 0) < MAX_DISPATCH_ATTEMPTS:
                    eligible.append(candidate)
            if not eligible:
                return {"job": None}
            # Prefer the highest dev coverage available for each agent, then
            # dispatch agents in submission order.
            best = {}
            for candidate in eligible:
                agent = candidate["agent_id"]
                score = candidate.get("registered_fraction") or 0
                if agent not in best or score > best[agent][0]:
                    best[agent] = (score, candidate)
            candidate = min((item[1] for item in best.values()), key=lambda c: c["t_submitted"])
            exp, agent = candidate["exp_id"], candidate["agent_id"]
            job = {"exp_id": exp, "agent_id": agent, "status": "queued",
                   "attempts": jobs.get(exp, {}).get("attempts", 0) + 1}
            jobs[exp] = job
            owners[agent] = exp
            queue["last_dispatch"] = current
            sset("verification", queue)
            slog("verification_dispatch", launch_id=launch_id, exp_id=exp,
                 agent_id=agent, attempt=job["attempts"])
            return {"job": job}

    @api.post("/verification/{exp_id}")
    async def update_verification(exp_id: str, request: Request):
        body = await request.json()
        async with lock:
            queue = sget("verification", {})
            job = queue.get("jobs", {}).get(exp_id)
            if not job:
                return {"ok": False}
            if body.get("status") == "running" and job["status"] == "queued":
                job["status"] = "running"
            if body.get("status") == "done":
                job["status"] = "done"
                job["outcome"] = body.get("outcome", "verdict")
            if body.get("status") == "failed":
                # The verify call crashed before a verdict: re-queue until attempts run out.
                if job["attempts"] < MAX_DISPATCH_ATTEMPTS:
                    job.update(status="queued", retryable=True, error=body.get("error"))
                else:
                    job.update(status="done", outcome="verify_failed", error=body.get("error"))
            if body.get("attempt") == job["attempts"] and job["status"] == "queued":
                if body.get("call_id"):
                    job["call_id"] = body["call_id"]
                elif body.get("retryable") is True and job["attempts"] < MAX_DISPATCH_ATTEMPTS:
                    job["retryable"] = True
                elif body.get("retryable") is True:
                    job.update(status="done", outcome="dispatch_failed")
                else:
                    job["outcome"] = "dispatch_unconfirmed"
            sset("verification", queue)
            slog("verification_update", exp_id=exp_id, status=job.get("status"),
                 outcome=job.get("outcome"), call_id=job.get("call_id"))
            return {"ok": True, "job": job}

    @api.get("/verification/{exp_id}")
    def get_verification(exp_id: str):
        queue = sget("verification", {})
        job = queue.get("jobs", {}).get(exp_id)
        if not job:
            candidate = sget("candidates", {}).get(exp_id, {})
            if not candidate.get("t_submitted"):
                return JSONResponse({"error": "unknown experiment"}, status_code=404)
            return {"exp_id": exp_id, "agent_id": candidate["agent_id"], "status": "queued", "attempts": 0}
        return job

    @api.get("/events")
    def get_events(
        since: str | None = None,
        agent_id: str | None = None,
        kind: str | None = None,
        limit: int = EVENT_LIMIT_DEFAULT,
    ):
        out = []
        try:
            with open(events_path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if since and str(ev.get("t", "")) <= since:
                        continue
                    if agent_id and ev.get("agent_id") != agent_id:
                        continue
                    if kind and ev.get("kind") != kind:
                        continue
                    out.append(ev)
        except FileNotFoundError:
            pass
        limit = min(limit, EVENT_LIMIT_MAX)
        return {"events": out[-limit:] if limit else out, "count": len(out)}

    agents_cache: dict = {}

    @api.get("/agents")
    def get_agents():
        hit = agents_cache.get("v")
        if hit and time.time() - hit[0] < AGENTS_CACHE_S:
            return hit[1]
        body = _agents_body()
        agents_cache["v"] = (time.time(), body)
        return body

    def _agents_body():
        agents = sget("agents", {})
        spend = sget("spend", {})
        cands = sget("candidates", {})
        best = {}
        for c in cands.values():
            a = c.get("agent_id")
            if not a:
                continue
            cur = best.get(a)
            better = cur is None or (c.get("pass") and not cur.get("pass")) or (
                c.get("pass") == cur.get("pass") and c.get("rating", 0) > cur.get("rating", 0)
            )
            if better:
                best[a] = c
        return {
            "agents": [
                {**rec, "spent": spend.get(a, 0.0), "cap": cap(), "best_verdict": best.get(a)}
                for a, rec in agents.items()
            ]
        }

    @api.post("/archive")
    async def post_archive(request: Request):
        body = await request.json()
        entry = {
            "t": now(),
            "agent_id": body.get("agent_id"),
            "title": body.get("title", ""),
            "summary": body.get("summary", ""),
            "tags": body.get("tags", []),
        }
        qwords = words(f"{entry['title']} {entry['summary']} {' '.join(entry['tags'])}")
        archive = list(sget("archive", []))
        scored = sorted(
            ((jaccard(qwords, words(f"{e['title']} {e['summary']} {' '.join(e.get('tags', []))}")), e) for e in archive),
            key=lambda x: x[0],
            reverse=True,
        )
        top = scored[0] if scored else (0.0, None)
        async with lock:
            archive = list(sget("archive", []))
            entry["id"] = len(archive)
            archive.append(entry)
            sset("archive", archive)
            with open(archive_path, "a") as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
            request_commit()
        return {
            "ok": True,
            "id": entry["id"],
            "near_duplicate": top[0] >= NEAR_DUP_THRESHOLD,
            "similarity": round(top[0], 3),
            "duplicate_of": top[1] if top[0] >= NEAR_DUP_THRESHOLD and top[1] else None,
        }

    @api.get("/archive/search")
    def search_archive(q: str = "", limit: int = 10):
        qwords = words(q)
        archive = sget("archive", [])
        scored = [
            (
                round(jaccard(qwords, words(f"{e['title']} {e['summary']} {' '.join(e.get('tags', []))}")), 3),
                e,
            )
            for e in archive
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        results = [
            {**e, "similarity": s, "near_duplicate": s >= NEAR_DUP_THRESHOLD}
            for s, e in scored[: max(1, min(limit, 50))]
            if s > 0
        ]
        return {"results": results, "count": len(archive)}

    @api.get("/budget/{agent_id}")
    def get_budget(agent_id: str):
        spend = sget("spend", {})
        return {"agent_id": agent_id, "spent": spend.get(agent_id, 0.0), "cap": cap()}

    @api.post("/killswitch")
    async def set_killswitch(request: Request):
        body = await request.json()
        on = body.get("on")
        if not isinstance(on, bool):
            return JSONResponse({"error": "on must be a boolean"}, status_code=400)
        async with lock:
            sset("killswitch", on)
            ev = {"t": now(), "agent_id": body.get("agent_id"), "kind": "killswitch", "payload": {"on": on}}
            with open(events_path, "a") as f:
                f.write(json.dumps(ev, separators=(",", ":")) + "\n")
            request_commit()
        return {"ok": True, "on": on}

    @api.get("/killswitch")
    def get_killswitch():
        return {"on": bool(sget("killswitch", False))}

    @api.get("/leaderboard")
    def leaderboard():
        cands = list(sget("candidates", {}).values())
        cands.sort(key=lambda c: c.get("rating", ELO_START), reverse=True)
        return {"champion": sget("champion", None), "candidates": cands}

    def _safe_exp_dir(agent_id: str, exp_id: str):
        import pathlib

        for part in (agent_id, exp_id):
            if not part or "/" in part or ".." in part or part.startswith("."):
                raise HTTPException(400, "bad path component")
        try:
            runs_volume.reload()
        except Exception:
            pass
        d = pathlib.Path("/runs") / agent_id / exp_id
        if not d.is_dir():
            raise HTTPException(404, "experiment dir not found")
        return d

    # /runs/shared is a real directory, so these routes are declared before the
    # per-experiment ones: /runs/shared/<agent>/<exp> must not be read as an agent.
    @api.get("/runs/shared")
    def list_shared_files():
        import pathlib

        root = _shared_root()
        if not root.is_dir():
            return {"files": []}
        return {"files": sorted(
            p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())}

    @api.get("/runs/shared/{name:path}")
    def get_shared_file(name: str):
        import pathlib

        from fastapi.responses import FileResponse

        root = _shared_root()
        target = (root / name).resolve()
        # Path traversal guard: the resolved path must stay inside /runs/shared
        # (this also rejects absolute names, .. and symlinks pointing outside).
        if not name or target == root or not target.is_relative_to(root):
            raise HTTPException(400, "bad shared path")
        if not target.is_file():
            # Files dropped on the volume after a sandbox started are invisible to
            # that sandbox; the hub reloads so `zs shared` can still fetch them.
            try:
                runs_volume.reload()
            except Exception:
                pass
        if not target.is_file():
            raise HTTPException(404, "shared file not found")
        return FileResponse(str(target))

    def _shared_root():
        import pathlib

        try:
            runs_volume.reload()
        except Exception:
            pass
        return (pathlib.Path("/runs") / "shared").resolve()

    @api.get("/runs/{agent_id}/{exp_id}/files")
    def list_run_files(agent_id: str, exp_id: str, subdir: str = ""):
        import pathlib

        base = _safe_exp_dir(agent_id, exp_id).resolve()
        root = (base / subdir).resolve()
        if not str(root).startswith(str(base)):
            raise HTTPException(400, "bad subdir")
        files = sorted(
            str(pathlib.Path(subdir) / p.relative_to(root))
            for p in root.rglob("*")
            if p.is_file()
        )
        return {"files": files}

    @api.get("/runs/{agent_id}/{exp_id}/file")
    def get_run_file(agent_id: str, exp_id: str, path: str):
        import pathlib

        from fastapi.responses import FileResponse

        base = _safe_exp_dir(agent_id, exp_id)
        target = (base / path).resolve()
        if not str(target).startswith(str(base.resolve())):
            raise HTTPException(404, "file not found")
        if not target.is_file():
            # Files written by gateway GPU jobs are invisible until this mount reloads.
            try:
                runs_volume.reload()
            except Exception:
                pass
        if not target.is_file():
            raise HTTPException(404, "file not found")
        return FileResponse(str(target))

    return api
