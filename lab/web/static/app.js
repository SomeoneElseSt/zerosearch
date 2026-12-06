const LAUNCH_NAMES = {
  "lab-fdb579": "Test run 1", "lab-ad87d2": "Test run 2", "lab-e72f9d": "Test run 3", "lab-495579": "Test run 4",
  "lab-6ac991": "City splats", "lab-a5ac3e": "City splats (helpers)", "lab-6c16c7": "Wildfire Kaggle",
  "lab-d76f1e": "SiClink Kaggle (stopped)", "lab-eb6f2a": "EEG motor-imagery Kaggle",
};
const launchName = (id) => LAUNCH_NAMES[id] || id;
// zerosearch UI — ARTEX-style: sidebar tabs, overview, main agent (sessions), lineage graph, findings.
// All state is derived from hub events (ARCH.md schema). Live: /api/* proxy. Fallback/demo: fixture.json.
"use strict";

const POLL_MS = 3000;
const SNAPSHOT_POLL_MS = 15000;
const EVENT_LIMIT = 5000;
const ACTIVITY_LIMIT = 100;
const ATTENTION_WINDOW_MS = 2 * 60 * 60 * 1000;
const DISMISSED_ATTENTION_KEY = "zerosearch-dismissed-attention";
const CURSOR_OVERLAP_MS = 1000;
const GPU_CAP = 2;
const IS_MAIN = (id) => /-(director|main)$/.test(String(id || ""));
const DEADLINE = new Date("2026-12-06T19:00:00Z"); // 11:00 PST
const params = new URLSearchParams(location.search);
const DEMO = params.has("demo");
const FORCE_FIXTURE = params.has("fixture");
const DEMO_SPEED = Number(params.get("speed") || 40);

// ---------- icons (lucide-style paths) ----------
const ICONS = {
  overview: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
  main: '<path d="M12 8V4H8"/><rect x="4" y="8" width="16" height="12" rx="2"/><path d="M2 14h2M20 14h2M15 13v2M9 13v2"/>',
  graph: '<circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="12" cy="18" r="3"/><path d="M6 9v1a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V9M12 12v3"/>',
  findings: '<path d="M9.94 14.06 3 21M14 3l7 7-5 1-4 4-1 5-7-7 5-1 4-4z"/>',
  agent: '<rect x="4" y="8" width="16" height="12" rx="2"/><path d="M12 8V4M9 13v2M15 13v2"/>',
  gpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
  flask: '<path d="M9 3h6M10 3v6L4.5 19a1.5 1.5 0 0 0 1.3 2h12.4a1.5 1.5 0 0 0 1.3-2L14 9V3"/><path d="M7 15h10"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  crown: '<path d="m2 7 5 5 5-8 5 8 5-5-2 12H4z"/>',
  spark: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M5.6 18.4l2.8-2.8M15.6 8.4l2.8-2.8"/>',
  bulb: '<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>',
  dollar: '<path d="M12 2v20M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>',
  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  branch: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="9" r="2"/><path d="M6 7v10M18 11c0 4-6 3-10 6"/>',
  merge: '<circle cx="6" cy="5" r="2"/><circle cx="18" cy="5" r="2"/><circle cx="12" cy="19" r="2"/><path d="M6 7c0 6 6 6 6 10M18 7c0 6-6 6-6 10"/>',
  alert: '<path d="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  swap: '<path d="M16 3l4 4-4 4M20 7H4M8 21l-4-4 4-4M4 17h16"/>',
  trophy: '<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  doc: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/>',
};
const icon = (name, cls = "") => `<svg class="i ${cls}" viewBox="0 0 24 24">${ICONS[name] || ""}</svg>`;
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtMoney = (v) => "$" + (v || 0).toFixed(v >= 100 ? 0 : 2);
const fmtTime = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function ago(t, now) {
  const s = Math.max(0, (now - new Date(t)) / 1000);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m ago`;
}
const gpuKey = (g) => String(g || "cpu").replace("-80GB", "");
const gpuChip = (g, n) => `<span class="gpu gpu-${esc(gpuKey(g))}">${icon("gpu")}${esc(gpuKey(g))}${n > 1 ? "×" + n : ""}</span>`;

// ---------- state derivation ----------
function derive(events, extra, mode) {
  const agents = new Map();
  const ensure = (id) => {
    if (!agents.has(id)) agents.set(id, { id, parents: [], gen: 0, island: 0, skills: [], status: "running", idea: null, experiments: [], gpus: {}, spent: 0, verdicts: [], wins: 0, passes: 0, best: null, findings: [], spawned: null, mode: "seed", reason: "", provider: null, events: [], submitted: 0 });
    return agents.get(id);
  };
  const S = { agents, events, main: [], attention: [], findings: [], open: new Map(), spent: 0, experiments: 0, passes: 0, verdicts: 0, champion: null, promotions: [], passSeries: [], now: new Date(), gpuNow: 0, byGpu: {}, submitted: 0 };
  for (const e of events) {
    const id = e.agent_id;
    const p = e.payload || {};
    S.spent += Number(e.cost_usd || 0);
    if (e.kind === "attention") {
      S.attention.push(e);
      S.main.push(e);
      continue;
    }
    if (e.kind === "killswitch") S.killswitch = !!p.on;
    if (!id || id === "orchestrator" || id === "watchdog" || id === "verifier") { S.main.push(e); }
    if (!id || id === "orchestrator" || id === "watchdog" || id === "verifier") continue;
    const a = ensure(id);
    a.events.push(e);
    a.spent += Number(e.cost_usd || 0);
    switch (e.kind) {
      case "agent_spawned":
        a.spawned = e.t; a.parents = p.parents || (e.parent_id ? [e.parent_id] : []); a.gen = p.gen ?? 0;
        a.island = p.island ?? 0; a.skills = [...(p.skills || [])]; a.mode = p.mode || (a.parents.length > 1 ? "crossover" : a.parents.length ? "child" : "seed");
        a.reason = p.reason || ""; a.provider = p.model || p.provider || null; S.main.push(e); break;
      case "idea": a.idea = { title: p.title || "", text: p.text || "" }; break;
      case "skill_injected": for (const sk of (p.skills || (p.skill ? [p.skill] : []))) if (!a.skills.includes(sk)) a.skills.push(sk); S.main.push(e); break;
      case "experiment_started": S.open.set(p.exp_id || id + e.t, { agent: id, gpu: e.gpu_type, n: e.gpu_count || 1, t: e.t }); break;
      case "experiment_finished": {
        S.open.delete(p.exp_id || "");
        S.experiments++; a.experiments.push({ exp: p.exp_id, gpu: e.gpu_type, status: p.status, t: e.t, cost: e.cost_usd });
        const g = gpuKey(e.gpu_type); a.gpus[g] = (a.gpus[g] || 0) + 1; S.byGpu[g] = (S.byGpu[g] || 0) + 1; break;
      }
      case "candidate_submitted": S.submitted++; a.submitted++; S.main.push(e); break;
      case "candidate_rejected": S.main.push(e); break;
      case "verdict":
        S.verdicts++; a.verdicts.push({ ...p, t: e.t });
        if (p.pass) { a.passes++; S.passes++; S.passSeries.push(e.t); }
        if (p.beats_champion) a.wins++;
        if (p.rating != null) a.best = Math.max(a.best ?? -1e9, p.rating);
        S.findings.push({ type: p.pass ? "pass" : "fail", agent: id, t: e.t, title: p.pass ? "Verified by the orchestrator" : "Rejected by the orchestrator", text: (p.exp_id || "") + (p.reason ? " · " + p.reason : ""), beats: p.beats_champion });
        break;
      case "promoted":
        S.champion = id; S.promotions.push({ t: e.t, agent: id, caption: p.caption || `${id} takes the lead`, level: p.level });
        S.findings.push({ type: "promoted", agent: id, t: e.t, title: p.caption || "Director's pick", text: `${p.exp_id || ""}${p.level ? " · level: " + p.level : ""}` });
        S.main.push(e); break;
      case "finding": if (p.kind === "goal_check") break; a.findings.push({ t: e.t, text: p.summary || p.text || "" }); S.findings.push({ type: p.wedge >= 0.5 ? "wedge" : "finding", agent: id, t: e.t, title: p.title || "Finding", text: p.summary || p.text || "", novel: p.novel, wedge: p.wedge }); break;
      case "agent_killed": a.status = "killed"; S.main.push(e); break;
      case "agent_finished": a.status = "finished"; S.main.push(e); break;
      case "nudge": case "gpu_decision": case "provider_switch": case "budget_exceeded": case "llm_429": S.main.push(e);
        if (e.kind === "provider_switch") a.provider = p.to || a.provider; break;
    }
  }
  for (const o of S.open.values()) { S.gpuNow += o.n; const a = agents.get(o.agent); if (a) a.activeGpu = o.gpu; }
  // merge hub /agents + /leaderboard extras when live
  for (const x of extra.agents || []) {
    const a = ensure(x.agent_id); if (x.status) a.status = x.status; if (x.skills?.length) a.skills = [...new Set([...a.skills, ...x.skills])];
    if (!a.parents.length && (x.parents?.length || x.parent_id)) a.parents = x.parents?.length ? x.parents : [x.parent_id];
    if (x.island != null) a.island = x.island;
  }
  S.leaderboard = extra.leaderboard || [];
  for (const l of S.leaderboard) { const a = agents.get(l.agent_id); if (a && l.method_md) a.method = l.method_md; if (a && l.thumbnails) a.thumbs = l.thumbnails; }
  // Crown only what the hub declares champion. candidates[0] is just the top
  // submission — crowning it makes the card show a "winner" with no verified result.
  if (!S.champion) {
    const c = extra.champion !== undefined ? extra.champion : S.leaderboard[0];
    if (c) S.champion = typeof c === "string" ? c : c.agent_id || c.id || null;
  }
  // generations from lineage if not provided
  const genOf = (a, seen = new Set()) => { if (seen.has(a.id)) return 0; seen.add(a.id); const ps = a.parents.map((p) => agents.get(p)).filter(Boolean); return ps.length ? 1 + Math.max(...ps.map((q) => genOf(q, seen))) : 0; };
  for (const a of agents.values()) a.gen = Math.max(a.gen || 0, genOf(a));
  const last = events.length ? new Date(events[events.length - 1].t) : new Date();
  S.now = mode === "demo" || mode === "fixture" ? last : new Date();
  S.findings.sort((x, y) => new Date(y.t) - new Date(x.t));
  return S;
}

// ---------- data loading ----------
const store = {
  mode: "connecting", events: [], extra: {}, liveEvents: null, snapshots: {},
  fixture: null, demoIdx: 0, demoResetAt: 0, lastChecked: null,
};

async function getJSON(url) {
  try {
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10000) });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

async function loadFixture() {
  if (!store.fixture) store.fixture = await getJSON("fixture.json");
  return store.fixture;
}

function mergeEvents(previous, fresh, since) {
  const overlapStart = Date.parse(since);
  const seen = new Set();
  // Deduplicate the cursor overlap, including events with the same timestamp.
  for (let i = previous.length - 1; i >= 0; i--) {
    if (Date.parse(previous[i].t) < overlapStart) break;
    seen.add(JSON.stringify(previous[i]));
  }
  const appended = fresh.filter((event) => {
    const key = JSON.stringify(event);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  if (!appended.length) return previous;
  return previous.concat(appended).sort((a, b) => a.t.localeCompare(b.t)).slice(-EVENT_LIMIT);
}

async function refreshSnapshots() {
  const [agents, leaderboard] = await Promise.all([getJSON("/api/agents"), getJSON("/api/leaderboard")]);
  const incoming = {
    agents: agents?.agents,
    leaderboard: leaderboard?.leaderboard || leaderboard?.candidates,
    champion: leaderboard?.champion ?? null,
  };
  let changed = false;
  for (const [name, value] of Object.entries(incoming)) {
    if (name !== "champion" && !Array.isArray(value)) continue;
    if (JSON.stringify(value) === JSON.stringify(store.snapshots[name])) continue;
    store.snapshots[name] = value;
    changed = true;
  }
  if (changed && store.mode === "live") updateData();
  window.setTimeout(refreshSnapshots, SNAPSHOT_POLL_MS);
}

async function showFixture() {
  const fixture = await loadFixture();
  if (!fixture) {
    document.getElementById("page").innerHTML = '<p class="muted" role="status">Run data is unavailable.</p>';
    document.getElementById("mode-label").textContent = "Data unavailable";
    return false;
  }
  store.events = fixture.events || [];
  store.extra = { agents: fixture.agents, leaderboard: fixture.leaderboard };
  store.mode = "fixture";
  updateData();
  return true;
}

async function pollLive() {
  const previous = store.liveEvents;
  const last = previous?.at(-1)?.t;
  const since = last && new Date(Date.parse(last) - CURSOR_OVERLAP_MS).toISOString().replace("Z", "+00:00");
  const cursor = since ? `&since=${encodeURIComponent(since)}` : "";
  const result = await getJSON(`/api/events?limit=${EVENT_LIMIT}${cursor}`);
  const events = Array.isArray(result) ? result : result?.events;

  if (Array.isArray(events)) {
    let next = previous;
    if (last) next = mergeEvents(previous, events, since);
    else if (events.length || previous === null) next = events.slice().sort((a, b) => a.t.localeCompare(b.t));
    const firstLive = previous === null;
    const changed = store.mode !== "live" || next !== previous;
    store.liveEvents = next;
    store.events = next;
    store.extra = store.snapshots;
    store.mode = "live";
    store.lastChecked = new Date();
    if (changed) updateData();
    else updateRunChrome();
    if (firstLive) void refreshSnapshots();
  } else if (previous !== null) {
    store.mode = "reconnecting";
    updateRunChrome();
  } else if (store.mode !== "fixture") {
    await showFixture();
  }
  window.setTimeout(pollLive, POLL_MS);
}

async function playDemo() {
  const fixture = await loadFixture();
  if (!fixture) {
    await showFixture();
    return;
  }
  const events = fixture.events || [];
  if (store.demoIdx >= events.length) {
    if (!store.demoResetAt) store.demoResetAt = Date.now() + 4000;
    if (Date.now() < store.demoResetAt) {
      window.setTimeout(playDemo, 700);
      return;
    }
    store.demoIdx = 0;
    store.demoResetAt = 0;
  }
  const speed = Number.isFinite(DEMO_SPEED) ? DEMO_SPEED : 40;
  store.demoIdx = Math.min(events.length, store.demoIdx + Math.max(1, Math.round(speed / 20)));
  store.mode = "demo";
  store.events = events.slice(0, store.demoIdx);
  store.extra = { leaderboard: fixture.leaderboard };
  updateData();
  window.setTimeout(playDemo, 700);
}

// ---------- lab hub adapter ----------
// The lab hub has no single event log: build the same event stream the UI already
// renders from its agents, tasks, findings, loop logs and operator messages.
let labLoop = null;                 // loop.yaml as served by the hub
const labLoopState = new Map();     // agentId -> {cycle, steps_done, current_step, log}
const LAB_DONE = new Set(["done", "finished", "stopped", "retired"]);
const LAB_KILLED = new Set(["killed", "failed", "error"]);
const labStatus = (s) => LAB_DONE.has(s) ? "finished" : LAB_KILLED.has(s) ? "killed" : "running";
const stepTitle = (id) => labLoop?.steps?.find((s) => s.id === id)?.title || id;

async function postJSON(url, body) {
  try {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(10000) });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

function labEvents(agents, tasks, findings, loops, messages, hubEvents) {
  const events = [];
  const taskById = new Map(tasks.map((t) => [t.id, t]));
  const add = (t, agent_id, kind, payload, extra = {}) => { if (t) events.push({ t, agent_id, kind, payload, ...extra }); };
  for (const a of agents) {
    const task = taskById.get(a.task_id);
    add(a.started_at, a.id, "agent_spawned", { role: a.role === "director" ? "main" : "researcher", model: "subq-savant-latest", direction: task?.title || "", task_id: a.task_id });
  }
  for (const t of tasks) {
    add(t.created_at, t.created_by, "main_spawn", { title: t.title, brief: t.brief, task_id: t.id, source_task_ids: t.source_task_ids || [] });
    if (t.status === "closed") add(t.t, t.created_by, "task_closed", { title: t.title, outcome: t.outcome, task_id: t.id });
  }
  for (const f of findings) add(f.created_at || f.t, f.agent_id, "finding", { title: f.title, summary: f.summary, text: f.summary, novel: f.novel, wedge: f.wedge, duplicate_of: f.duplicate_of, exp_id: f.exp_id });
  agents.forEach((a, i) => {
    for (const entry of loops[i]?.log || []) add(entry.t, a.id, "loop_step", { step: entry.step, ok: entry.ok, failed: entry.failed || [], entry: entry.entry, cycle: entry.cycle });
    for (const m of messages[i]?.messages || []) add(m.t, a.id, "operator_steer", { agent_id: a.id, target: a.id, message: m.text });
  });
  for (const e of hubEvents) if (LAUNCH_ID.test(e.agent_id || "")) events.push(e);
  return events.sort((x, y) => String(x.t).localeCompare(String(y.t)));
}

async function pollLab() {
  if (!labLoop) labLoop = await getJSON("/api/loop");
  const [agents, tasks, findings, hubEvents] = await Promise.all([
    getJSON("/api/agents"), getJSON("/api/tasks"), getJSON("/api/findings"), getJSON(`/api/events?limit=${EVENT_LIMIT}`),
  ]);
  if (!Array.isArray(agents)) {
    store.mode = store.liveEvents ? "reconnecting" : "connecting";
    updateRunChrome();
    window.setTimeout(pollLab, POLL_MS);
    return;
  }
  // Only real launches (lab-<hex>-...): hub smoke tests use other ids.
  const lab = agents.filter((a) => LAUNCH_ID.test(a.id));
  const ids = new Set(lab.map((a) => a.id));
  const enc = encodeURIComponent;
  const [loops, messages] = await Promise.all([
    Promise.all(lab.map((a) => getJSON(`/api/loop/${enc(a.id)}`))),
    Promise.all(lab.map((a) => getJSON(`/api/agents/${enc(a.id)}/messages?after=0`))),
  ]);
  lab.forEach((a, i) => { if (loops[i]) labLoopState.set(a.id, loops[i]); });
  const labTasks = (Array.isArray(tasks) ? tasks : []).filter((t) => ids.has(t.created_by));
  const labFindings = (Array.isArray(findings) ? findings : []).filter((f) => ids.has(f.agent_id));
  const extraEvents = Array.isArray(hubEvents) ? hubEvents : hubEvents?.events || [];
  const events = labEvents(lab, labTasks, labFindings, loops, messages, extraEvents);
  const changed = JSON.stringify(events) !== JSON.stringify(store.liveEvents);
  store.liveEvents = events;
  store.events = events;
  store.extra = { agents: lab.map((a) => ({ agent_id: a.id, status: labStatus(a.status) })) };
  store.mode = "live";
  store.lastChecked = new Date();
  if (changed) updateData();
  else updateRunChrome();
  window.setTimeout(pollLab, POLL_MS);
}

function loopChecklist(agentId, compact) {
  const st = labLoopState.get(agentId);
  const steps = labLoop?.steps || [];
  if (!st || !steps.length) return "";
  const done = new Set(st.steps_done || []);
  const lastFail = (st.log || []).filter((x) => x.cycle === st.cycle && !x.ok).at(-1);
  const chips = steps.map((s) => {
    const state = done.has(s.id) ? "done" : s.id === st.current_step ? "cur" : "todo";
    const failed = state !== "done" && lastFail?.step === s.id ? " failed" : "";
    return `<span class="ls ${state}${failed}" title="${esc(s.title)}${failed ? " — last attempt rejected by Snap" : ""}">${compact ? "" : esc(s.title)}</span>`;
  }).join("");
  return `<div class="loopcheck${compact ? " compact" : ""}"><span class="cyc">cycle ${esc(st.cycle)}</span>${chips}</div>`;
}

// ---------- routing ----------
const ROUTES = [
  { id: "overview", label: "Overview", icon: "overview" },
  { id: "main", label: "Main agent", icon: "main" },
  { id: "lineage", label: "Lineage", icon: "graph" },
  { id: "findings", label: "Findings", icon: "findings" },
];
let route = (location.hash || "#overview").slice(1).split("/");
window.addEventListener("hashchange", () => { route = (location.hash || "#overview").slice(1).split("/"); render(); });
let S = null;
let selectedSession = "__main";
let findingFilter = "all";
const seenNodes = new Set();

function updateData() {
  S = derive(store.events, store.extra, store.mode);
  render();
}

function updateRunChrome() {
  const labels = { connecting: "Connecting…", live: "Live run", reconnecting: "Reconnecting…", demo: "Demo replay", fixture: "Sample data" };
  const dot = document.getElementById("mode-dot");
  const dotStyle = store.mode === "live" ? "live" : store.mode === "connecting" ? "" : "demo";
  dot.className = `dot ${dotStyle}`;
  document.getElementById("mode-label").textContent = labels[store.mode] + (S?.killswitch ? " · KILLSWITCH ON" : "");
  document.getElementById("events-pill").textContent = `Events: ${store.events.length}`;
  document.getElementById("last-updated").textContent = `Last updated ${store.lastChecked ? store.lastChecked.toLocaleTimeString() : "—"}`;
  const now = ["live", "reconnecting", "connecting"].includes(store.mode) ? Date.now() : S?.now;
  updateAttention(Number(now));
  const left = DEADLINE - now;
  document.getElementById("deadline").innerHTML = `${icon("clock")} ${left > 0 ? Math.floor(left / 3.6e6) + "h " + Math.floor((left % 3.6e6) / 6e4) + "m to deadline" : "deadline reached"}`;
  for (const label of document.querySelectorAll("[data-relative]")) {
    label.textContent = ago(label.dataset.relative, now);
  }
}

const attentionBanner = document.getElementById("attention-banner");
const attentionShortcut = document.getElementById("attention-shortcut");
const attentionSummary = attentionBanner.querySelector("summary");
const attentionList = attentionBanner.querySelector(".attention-list");
const dismissedAttention = new Set();
let visibleAttention = [];

try {
  const saved = JSON.parse(localStorage.getItem(DISMISSED_ATTENTION_KEY));
  if (Array.isArray(saved)) {
    for (const key of saved) dismissedAttention.add(key);
  }
} catch {}

function attentionKey(event) {
  return JSON.stringify([event.t, event.payload?.source || ""]);
}

function attentionRow(event, index) {
  const { source, severity, message, fix } = event.payload || {};
  const level = severity === "critical" ? "critical" : "warn";
  return `<li class="attention-alert ${level}">
    <div class="attention-meta"><strong>${level === "critical" ? "Critical" : "Warning"}</strong>
      <span>${esc(source || "System")}</span><time datetime="${esc(event.t)}">${fmtTime(event.t)}</time>
    </div>
    <div class="attention-message">${esc(message || "Attention required")}</div>
    ${fix ? `<div class="attention-fix"><strong>Suggested fix</strong> ${esc(fix)}</div>` : ""}
    <button type="button" data-dismiss-attention="${index}">Dismiss</button>
  </li>`;
}

function updateAttention(now) {
  const recent = (S?.attention || []).filter((event) => {
    const age = now - Date.parse(event.t);
    return age >= 0 && age < ATTENTION_WINDOW_MS && !dismissedAttention.has(attentionKey(event));
  }).sort((first, second) => second.t.localeCompare(first.t));
  if (recent.length === visibleAttention.length && recent.every((event, i) => event === visibleAttention[i])) return;

  visibleAttention = recent;
  attentionBanner.hidden = !recent.length;
  attentionShortcut.hidden = !recent.length;
  if (!recent.length) {
    attentionBanner.open = false;
    attentionList.replaceChildren();
    return;
  }

  const critical = recent.some((event) => event.payload?.severity === "critical");
  attentionBanner.dataset.severity = critical ? "critical" : "warn";
  attentionShortcut.dataset.severity = attentionBanner.dataset.severity;
  document.getElementById("attention-count").textContent = recent.length;
  attentionSummary.innerHTML = `${icon("alert")} <strong>Attention</strong>
    <span class="attention-preview">${esc(recent[0].payload?.message || "Attention required")}</span>
    <span class="attention-count">${recent.length}</span>`;
  attentionList.innerHTML = recent.map(attentionRow).join("");
}

attentionBanner.addEventListener("toggle", () => {
  attentionShortcut.setAttribute("aria-expanded", String(attentionBanner.open));
});
attentionShortcut.addEventListener("click", () => {
  attentionBanner.open = !attentionBanner.open;
  if (attentionBanner.open) attentionSummary.focus();
});
attentionBanner.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !attentionBanner.open) return;
  attentionBanner.open = false;
  attentionSummary.focus();
  event.stopPropagation();
});
attentionList.addEventListener("click", (event) => {
  const button = event.target.closest("[data-dismiss-attention]");
  if (!button) return;
  const alert = visibleAttention[Number(button.dataset.dismissAttention)];
  if (!alert) return;
  dismissedAttention.add(attentionKey(alert));
  try {
    localStorage.setItem(DISMISSED_ATTENTION_KEY, JSON.stringify([...dismissedAttention].slice(-256)));
  } catch {}
  updateRunChrome();
  if (attentionBanner.hidden) document.querySelector("#nav .active")?.focus();
  else attentionSummary.focus();
});

function render() {
  const routeId = route[0] || "overview";
  const r = ROUTES.find((candidate) => candidate.id === routeId) || ROUTES[0];
  const page = r.id;
  document.getElementById("nav").innerHTML = ROUTES.map((item) => {
    const count = item.id === "findings" ? S?.findings.filter((f) => f.type !== "fail").length : item.id === "lineage" ? S?.agents.size : "";
    return `<a href="#${item.id}" class="${page === item.id ? "active" : ""}">${icon(item.icon)}<span>${item.label}</span><span class="count">${count ?? ""}</span></a>`;
  }).join("");
  document.getElementById("crumbs").innerHTML = `zerosearch <span class="faint">/</span> <b>${r.label}</b>`;
  updateRunChrome();
  if (!S) return;

  const el = document.getElementById("page");
  if (page === "main") el.innerHTML = pageMain();
  else if (page === "lineage") {
    const launches = launchList();
    const sel = launches.find((l) => l.id === lineageLaunchPick(launches));
    const key = `${sel?.id}|${sel?.mainId ? "dir" : "ga"}|${launches.length}`;
    if (el.dataset.lkey !== key) { el.innerHTML = pageLineageShell(sel, launches, sel?.mainId ? "director" : "ga"); el.dataset.lkey = key; }
    drawGraph();
    document.querySelectorAll("[data-launchpick]").forEach((b) => (b.onclick = () => { pickedLaunch = b.dataset.launchpick; render(); }));
    return;
  } else if (page === "findings") el.innerHTML = pageFindings();
  else {
    const previousActivity = captureActivityScroll(el.querySelector(".activity-feed"));
    el.innerHTML = pageOverview();
    restoreActivityScroll(previousActivity, el.querySelector(".activity-feed"));
  }
  bind();
}

function restoreActivityScroll(previous, next) {
  if (!previous) return;
  if (previous.hadFocus) next.focus({ preventScroll: true });
  if (!previous.anchor) return;
  const row = next.querySelector(`[data-activity-key="${CSS.escape(previous.anchor)}"]`);
  next.scrollTop = row ? row.offsetTop - previous.offset : previous.scrollTop;
}

function captureActivityScroll(feed) {
  if (!feed) return null;
  const scrollTop = feed.scrollTop;
  const row = scrollTop > 0 && [...feed.querySelectorAll("[data-activity-key]")].find(
    (entry) => entry.offsetTop + entry.offsetHeight > scrollTop
  );
  return {
    hadFocus: document.activeElement === feed,
    anchor: row?.dataset?.activityKey,
    offset: row ? row.offsetTop - scrollTop : 0,
    scrollTop,
  };
}

// ---------- pages ----------
function statCard(ic, label, value, sub) {
  return `<div class="card stat"><div class="stat-label">${icon(ic)}${label}</div><div class="stat-value">${value}</div><div class="stat-sub">${sub || ""}</div></div>`;
}
function pageOverview() {
  const launches = launchList();
  const latest = launches.at(-1) || null;
  const lev = latest ? S.events.filter((e) => eventLaunch(e, launches) === latest.id) : S.events;
  const lags = latest ? [...S.agents.values()].filter((a) => a.id.startsWith(latest.id + "-") && a.id !== latest.mainId) : [...S.agents.values()];
  const running = lags.filter((a) => a.status === "running").length;
  const launchGpu = {};
  for (const a of lags) for (const [g, n] of Object.entries(a.gpus)) launchGpu[g] = (launchGpu[g] || 0) + n;
  const gpuSub = Object.entries(launchGpu).map(([g, n]) => `${gpuChip(g)} <span>${n}</span>`).join(" ") || "no runs yet";
  const isReport = (e) => ["report", "finding"].includes(e.kind) && !(e.kind === "finding" && e.payload?.kind === "goal_check");
  const reportsN = lev.filter(isReport).length;
  const expN = lags.reduce((n, a) => n + a.experiments.length, 0);
  const submitted = lags.filter((a) => a.submitted).length;
  const stx = latest?.mainId ? liveTx.get(latest.mainId) : null;
  const orchStatus = !latest?.mainId ? "no orchestrator in this launch"
    : !stx ? "connecting"
    : stx.missing ? "down"
    : stx.openTool ? `working: ${stx.openTool}`
    : stx.thinking || stx.busy ? "working"
    : "waiting for reports";
  const reports = lev.filter(isReport).slice(-6).reverse();
  return `
  <div class="page-head"><div><h1>Overview</h1><p>Research agents reconstructing San Francisco · launch ${esc((latest?.id || "").slice(0, 8))} · live</p></div></div>
  <div class="grid-stats">
    ${statCard("agent", "Agents running", `${running}<small> / ${lags.length}</small>`, `<span style="color:var(--green)">${lags.filter((a) => a.status === "finished").length} finished</span><span style="color:var(--red)">${lags.filter((a) => a.status === "killed").length} killed</span>`)}
    ${statCard("gpu", "GPUs in use", `${S.gpuNow}<small> / ${GPU_CAP}</small>`, `<div class="bar" style="width:100%"><div style="width:${(100 * S.gpuNow) / GPU_CAP}%;background:var(--gpu-l40s)"></div></div>`)}
    ${statCard("flask", "Experiments", expN, gpuSub)}
    ${statCard("doc", "Reports", reportsN, "from agents this launch")}
    ${statCard("up", "Submitted", `${submitted}<small> / ${lags.length} agents</small>`, "agents that delivered a candidate")}
  </div>
  <div class="card">
    <div class="card-head"><div class="card-title">${icon("chat")} Director's view</div><span class="muted small">${esc(orchStatus)}</span></div>
    <div class="orch-view">
      <div class="muted small" style="margin-bottom:8px">Recent reports</div>
      ${reports.map((e) => `<div class="feed-item" style="cursor:pointer" data-agent="${esc(e.agent_id)}" data-find="${esc(e.t)}"><div class="small"><b>${esc(e.agent_id || "?")}</b> · ${esc(firstLine(e.payload?.title || e.payload?.text, 120))}</div><span class="when">${ago(e.t, S.now)}</span></div>`).join("") || `<div class="empty">no reports yet</div>`}
    </div>
  </div>
  <div class="two-col overview-feeds">
    <div class="card"><div class="card-head"><div class="card-title" id="activity-heading">${icon("activity")} Activity</div><a class="muted small" href="#main">open main agent →</a></div>
      <div class="card-body activity-feed" role="region" aria-labelledby="activity-heading" tabindex="0">${feed(S.events.slice(-ACTIVITY_LIMIT).reverse())}</div></div>
    <div class="card"><div class="card-head"><div class="card-title" id="overview-findings-heading">${icon("findings")} Findings</div><a class="muted small" href="#findings">all →</a></div>
      <div class="card-body" role="region" aria-labelledby="overview-findings-heading" tabindex="0">${findingRows(S.findings.filter((f) => f.type !== "fail").slice(0, 7))}</div></div>
  </div>`;
}

const KIND_TEXT = {
  agent_spawned: (e) => [`Spawned ${e.agent_id}`, `${(e.payload?.mode || "seed")}${e.payload?.parents?.length ? " of " + e.payload.parents.join(" × ") : ""} · skills: ${(e.payload?.skills || []).join(", ")}${e.payload?.reason ? " · " + e.payload.reason : ""}`],
  idea: (e) => [`Idea: ${e.payload?.title || ""}`, e.payload?.text],
  main_spawn: (e) => [`Director created ${e.payload?.task_id || "a task"}: ${e.payload?.title || ""}`, e.payload?.brief || ""],
  task_closed: (e) => [`Director closed ${e.payload?.task_id || "a task"}`, e.payload?.outcome || ""],
  loop_step: (e) => [`${stepTitle(e.payload?.step)} ${e.payload?.ok ? "done" : "sent back by Snap"} · cycle ${e.payload?.cycle ?? "?"}`, e.payload?.ok ? firstLine(e.payload?.entry, 140) : (e.payload?.failed || []).map((f) => f.question || f.name).join(" · ")],
  experiment_started: (e) => [`Experiment ${e.payload?.exp_id || ""} started`, `${e.gpu_type || "CPU"} · ${(e.payload?.tiles || []).length} tile(s)`],
  experiment_finished: (e) => [`Experiment ${e.payload?.exp_id || ""} ${e.payload?.status || "finished"}`, `${e.gpu_type || "CPU"} · ${fmtMoney(e.cost_usd)}${e.payload?.note ? " · " + e.payload.note : ""}`],
  candidate_submitted: (e) => [`Submitted ${e.payload?.exp_id || ""} for judging`, ""],
  verdict: (e) => [`Director ${e.payload?.pass ? "verified" : "rejected"} ${e.payload?.exp_id || ""}`, e.payload?.reason || ""],
  promoted: (e) => [`Director's pick: ${e.agent_id}`, e.payload?.caption || ""],
  finding: (e) => ["Finding", e.payload?.text],
  skill_injected: (e) => { const sks = e.payload?.skills || (e.payload?.skill ? [e.payload.skill] : []); return [`Injected skill${sks.length > 1 ? "s" : ""} ${sks.map((k) => `“${k}”`).join(", ")} into ${e.agent_id}`, e.payload?.reason]; },
  nudge: (e) => [e.payload?.by === "main_agent" ? `Main agent steered ${e.agent_id || ""}` : `Nudged ${e.agent_id || ""}`, e.payload?.operator ? `operator: ${e.payload?.message || ""}` : (e.payload?.by === "main_agent" ? `${e.payload?.message || ""}${e.payload?.reason ? " · why: " + e.payload.reason : ""}` : e.payload?.reason)],
  operator_steer: (e) => { const p = e.payload || {}; return [`Operator steer → ${p.target || p.agent_id || "?"}`, p.message || ""]; },
  supervisor_review: (e) => [`Main agent review: ${(e.payload?.actions || []).length} action(s)`, e.payload?.assessment || ""],
  candidate_rejected: (e) => [`Submission rejected: ${e.payload?.exp_id || ""}`, e.payload?.reason || ""],
  agent_killed: (e) => [`Killed ${e.agent_id}`, e.payload?.reason],
  agent_finished: (e) => [`${e.agent_id} finished`, e.payload?.reason],
  gpu_decision: (e) => [`GPU ${e.payload?.granted || e.gpu_type} granted to ${e.agent_id}`, `asked ${e.payload?.requested || "?"} · ${e.payload?.reason || ""}`],
  provider_switch: (e) => [`${e.agent_id} switched model`, `${e.payload?.from || ""} → ${e.payload?.to || ""} · ${e.payload?.reason || ""}`],
  budget_exceeded: (e) => [`${e.agent_id} hit its budget`, `${fmtMoney(e.payload?.spent)} of ${fmtMoney(e.payload?.cap)}`],
  spend: (e) => { const p = e.payload || {}; const top = Object.entries(p.by_item || {}).slice(0, 3).map(([k, v]) => `${k.replace(/^(ep-)?zerosearch-/, "")} ${fmtMoney(v)}`).join(" · "); return [`Spend ${fmtMoney(p.total_usd)} of ${fmtMoney(p.cap)} (Modal billing)`, top]; },
  attention: (e) => {
    const payload = e.payload || {};
    const label = payload.severity === "critical" ? "Critical alert" : "Warning";
    return [`${label} · ${payload.source || "System"}`, [payload.message, payload.fix && `Fix: ${payload.fix}`].filter(Boolean).join(" · ")];
  },
  killswitch: (e) => [`Kill switch ${e.payload?.on ? "ON" : "off"}`, ""],
  llm_429: (e) => [`${e.agent_id || "agent"} rate-limited`, "retrying with backoff"],
  selection: (e) => {
    const p = e.payload || {};
    if (!p.picked_agent) return ["Main agent picked no parent", [p.method, p.reason].filter(Boolean).join(" · ")];
    return [`Main agent picked ${p.picked_agent}`, [p.picked_exp, p.method === "main_agent" ? p.model : p.method, p.reason].filter(Boolean).join(" · ")];
  },
  skill_created: (e) => {
    const p = e.payload || {};
    return [`Main agent authored skill “${p.name || "?"}”`, [p.description, p.evidence?.length ? `evidence: ${p.evidence.join(", ")}` : ""].filter(Boolean).join(" · ")];
  },
  progress: (e) => {
    const p = e.payload || {};
    return [`turn ${p.turn ?? "?"} · ${Math.round((p.turn_age_s || 0) / 60)}m in${p.silent_s ? ` · ${Math.round(p.silent_s / 60)}m silent` : ""}`, p.activity || ""];
  },
};
function describe(e) { const f = KIND_TEXT[e.kind]; return f ? f(e) : [e.kind.replace(/_/g, " "), JSON.stringify(e.payload || {}).slice(0, 140)]; }
function feed(evs) {
  if (!evs.length) return `<div class="empty">no activity yet</div>`;
  return evs.map((e) => { const [what, detail] = describe(e); const main = !e.agent_id || ["orchestrator", "watchdog", "verifier"].includes(e.agent_id) || ["agent_spawned", "skill_injected", "nudge", "gpu_decision", "promoted", "attention"].includes(e.kind);
    const key = [e.t, e.agent_id, e.kind, e.payload?.exp_id].join("|");
    return `<div class="feed-item" data-activity-key="${esc(key)}"><span class="who ${main ? "main" : ""}">${esc(main ? "main agent" : e.agent_id)}</span><div><div class="what">${esc(what)}</div>${detail ? `<div class="detail">${esc(detail)}</div>` : ""}</div><span class="when" data-relative="${esc(e.t)}">${ago(e.t, S.now)}</span></div>`; }).join("");
}
const FINDING_BADGE = { promoted: ["b-champion", "pick"], pass: ["b-pass", "verified"], wedge: ["b-champion", "wedge"], finding: ["b-violet", "novel"], fail: ["b-fail", "rejected"] };
function findingRows(rows) {
  if (!rows.length) return `<div class="empty">no findings yet</div>`;
  return rows.map((f) => { const [cls, lbl] = FINDING_BADGE[f.type];
    return `<div class="finding-row" data-agent="${esc(f.agent)}" data-find="${esc(f.t)}"><span class="badge ${cls}"><span class="dot"></span>${lbl}</span><div><div class="title">${esc(f.title)} <span class="muted" style="font-weight:400">· ${esc(f.agent)}</span></div><div class="sub">${esc(mdPlain(f.text))}</div></div><span class="when muted small" data-relative="${esc(f.t)}">${ago(f.t, S.now)}</span></div>`; }).join("");
}

function statusBadge(a) {
  if (a.id === S.champion) return `<span class="badge b-champion"><span class="dot"></span>pick</span>`;
  return `<span class="badge b-${a.status}"><span class="dot"></span>${a.status}</span>`;
}
// ---------- launches (director mode) ----------
const LAUNCH_ID = /^(lab-[0-9a-f]+)-/;
function launchList() {
  const L = new Map();
  for (const e of S.events) {
    const m = LAUNCH_ID.exec(e.agent_id || "");
    const id = m ? m[1] : e.payload?.launch_id || null;
    if (!id) continue;
    if (!L.has(id)) L.set(id, { id, started: e.t, lastT: e.t, mainId: null });
    const l = L.get(id);
    if (e.t > l.lastT) l.lastT = e.t;
    if (e.kind === "agent_spawned" && e.payload?.role === "main") l.mainId = e.agent_id;
    if (!l.mainId && m && IS_MAIN(e.agent_id)) l.mainId = e.agent_id;
  }
  return [...L.values()].sort((a, b) => a.started.localeCompare(b.started));
}
function eventLaunch(e, sorted) {
  const m = LAUNCH_ID.exec(e.agent_id || "");
  if (m) return m[1];
  if (e.payload?.launch_id) return e.payload.launch_id;
  let pick = sorted[0];
  for (const l of sorted) if (l.started <= e.t) pick = l;
  return pick?.id || null;
}
const slugOf = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
const humanizeSlug = (s) => String(s || "").replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const prettyModel = (m) => {
  let s = String(m || "").replace(/-latest$/, "").replace(/^[\w-]+--[\w-]+-/, "").replace(/-server\.[\w.-]+$/, "").replace(/-/g, " ");
  return s.replace(/\b\w/g, (c) => c.toUpperCase()).replace(/\bSubq\b/i, "SubQ") || "orchestrator";
};
const firstLine = (s, n = 160) => { s = String(s || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
const mdPlain = (s, n = 200) => firstLine(String(s || "").replace(/[#*_>`\[\]]/g, ""), n);

// Story items the plumbing toggle hides. Everything not in the switch below
// (progress, orchestrator_lease, llm_429, gpu_decision, experiment_*, spend, …) is "sys".
function storyLine(e, ctx) {
  const p = e.payload || {};
  const it = (ic, tone, text, detail) => ({ t: e.t, ic, tone, text, detail, sys: false });
  const sys = () => { const [what, detail] = describe(e); return { t: e.t, ic: "activity", tone: "slate", text: what, detail, sys: true }; };
  switch (e.kind) {
    case "agent_spawned": {
      if (p.role === "main" || IS_MAIN(String(e.agent_id)))
        return it("main", "violet", `Director (${prettyModel(p.model)}) came online`, p.reason || "");
      const title = ctx.spawnTitle[slugOf(p.direction)] || p.direction || "a task";
      return it("agent", "violet", `${e.agent_id} picked up ${p.task_id || "a task"} — ${title}`, ctx.spawnBrief[slugOf(p.direction)] || p.reason || "");
    }
    case "main_spawn":
      return it("branch", "violet", `Director created ${p.task_id || "a task"} — ${p.title || ""}`, [p.brief, p.source_task_ids?.length ? `builds on: ${p.source_task_ids.join(", ")}` : ""].filter(Boolean).join("\n\n"));
    case "task_closed": return it("check", "green", `Director closed ${p.task_id || "a task"} — ${p.title || ""}`, p.outcome || "");
    case "loop_step": {
      const name = stepTitle(p.step);
      if (p.ok) return it("check", "green", `${name} ✓ (cycle ${p.cycle})`, p.entry || "");
      const missing = (p.failed || []).map((f) => `• ${f.question || f.name || f}`).join("\n");
      return it("x", "amber", `${name} not sufficiently done — Snap sent it back`, [missing && `Missing:\n${missing}`, p.entry && `Entry:\n${p.entry}`].filter(Boolean).join("\n\n"));
    }
    case "main_steer": return it("swap", "blue", `Director steered ${p.agent_id || e.agent_id || "?"}: ${firstLine(p.message, 110)}`, p.message || "");
    case "main_kill": return it("x", "red", `Director killed ${p.agent_id || "?"}: ${p.reason || "no reason given"}`);
    case "main_verify": return it("flask", "blue", `Director asked to verify ${p.exp_id || ""} of ${p.agent_id || "?"}`);
    case "nudge":
      if (p.by === "main_agent") return it("swap", "blue", `Director steered ${e.agent_id || p.agent_id || "?"}: ${firstLine(p.message, 110)}`, [p.message, p.reason && `why: ${p.reason}`].filter(Boolean).join("\n"));
      return it("alert", "amber", `Nudged ${e.agent_id || p.agent_id || "?"}: ${firstLine(p.message || p.reason, 110)}`, p.operator ? `operator: ${p.message || ""}` : "");
    case "report": return it("findings", "violet", `${e.agent_id} reported: ${firstLine(p.text, 110)}`, p.text || "");
    case "finding":
      if (p.kind === "goal_check") return sys();
      return it("findings", "violet", `${e.agent_id} reported a finding: ${firstLine(p.title || p.text, 110)}`, p.text || p.summary || "");
    case "candidate_submitted": return it("up", "blue", `${e.agent_id} submitted ${p.exp_id || "a result"} for judging`);
    case "candidate_rejected": return it("x", "amber", `Submission rejected: ${p.exp_id || ""}${p.reason ? " — " + p.reason : ""}`);
    case "verdict": return it("check", p.pass ? "green" : "red", `Director ${p.pass ? "verified" : "rejected"} ${p.exp_id || ""}`, p.reason || "");
    case "promoted": return it("trophy", "amber", `Director promoted ${e.agent_id} — ${p.caption || "its new pick"}`);
    case "agent_finished": return it("check", "green", `${e.agent_id} finished${p.reason ? ": " + p.reason : ""}`);
    case "agent_killed": return it("x", "red", `${e.agent_id} killed${p.reason ? " — " + p.reason : ""}`);
    case "operator_steer": return { ...it("chat", "blue", `You → ${p.target || p.agent_id || "?"}: ${firstLine(p.message, 110)}`, p.message || ""), operator: true };
    case "supervisor_review": return it("bulb", "violet", `Director review: ${firstLine(p.assessment, 130)}`, p.assessment || "");
    case "selection": return it("merge", "violet", `Main agent picked ${p.picked_agent || "no parent"}${p.picked_exp ? " · " + p.picked_exp : ""}`, [p.method, p.reason].filter(Boolean).join(" · "));
    case "skill_created": return it("spark", "violet", `Director authored skill “${p.name || "?"}”`, [p.description, p.evidence?.length ? `evidence: ${p.evidence.join(", ")}` : ""].filter(Boolean).join("\n"));
    case "skill_injected": return it("spark", "amber", `Injected skill${(p.skills || []).length > 1 ? "s" : ""} ${(p.skills || [p.skill]).filter(Boolean).map((k) => `“${k}”`).join(", ")} into ${e.agent_id}`, p.reason || "");
    case "idea": return it("bulb", "amber", `${e.agent_id} formed its idea — ${p.title || ""}`, p.text || "");
    case "attention": {
      const crit = p.severity === "critical";
      return it("alert", crit ? "red" : "amber", `${crit ? "Critical alert" : "Warning"} · ${p.source || "System"}: ${firstLine(p.message, 110)}`, [p.message, p.fix && `Fix: ${p.fix}`].filter(Boolean).join("\n"));
    }
    case "killswitch": return it("x", "red", `Kill switch ${p.on ? "ON" : "off"}`);
    case "budget_exceeded": return it("dollar", "amber", `${e.agent_id} hit its budget`, `${fmtMoney(p.spent)} of ${fmtMoney(p.cap)}`);
    case "goal_check": return sys();
    default: return sys();
  }
}
function storyMsg(item) {
  const [fg, bg] = [`var(--${item.tone})`, `var(--${item.tone}-bg)`];
  const inner = `<div class="h">${esc(item.text)}</div>${item.detail ? `<div class="b"><details><summary>details</summary><pre class="story-detail">${esc(item.detail)}</pre></details></div>` : ""}`;
  return `<div class="msg${item.sys ? " sys" : ""}${item.live ? " live" : ""}${item.operator ? " op" : ""}"><div class="ico" style="color:${fg};background:${bg}">${icon(item.ic)}</div><div><div class="bubble">${inner}</div><div class="t">${item.live ? "live now" : `${fmtTime(item.t)} · <span data-relative="${esc(item.t)}">${ago(item.t, S.now)}</span>`}</div></div></div>`;
}

// ---------- live transcript feed (session/rpc.jsonl) ----------
// Parses Pi RPC records into story items; the same file format backs the
// orchestrator and every research agent, so one parser serves both views.
const liveTx = new Map(); // agentId -> {at, items, thinking, busy, openTool, missing}
const TX_MIN_INTERVAL = 9000;
const TX_TAIL_LINES = 500;

const rpcArgsText = (r) => {
  const a = r.args;
  if (typeof a === "string") return a;
  if (!a || typeof a !== "object") return "";
  return a.command || a.path || JSON.stringify(a);
};

function parseRpcFeed(text, who) {
  const label = IS_MAIN(who) ? "Director" : who.split("-").slice(-1)[0];
  const items = [], tools = new Map(), open = new Map();
  let t = null, thinking = false, busy = null;
  for (const line of text.trim().split("\n").slice(-TX_TAIL_LINES)) {
    let r;
    try { r = JSON.parse(line); } catch { continue; }
    if (r.t) t = r.t;
    const at = t || new Date().toISOString();
    if (r.dir === "cmd") {
      if (r.cmd === "prompt" && r.message) items.push({ t: at, ic: "chat", tone: "slate", text: `prompt: ${firstLine(r.message, 120)}`, detail: r.message, sys: true });
      continue;
    }
    if (r.driver) {
      if (r.driver === "heartbeat") busy = !!r.busy;
      else if (r.driver === "settled" && r.text?.trim()) items.push({ t: at, ic: "chat", tone: "violet", text: `${label}: ${firstLine(r.text.trim(), 150)}`, detail: r.text.trim(), sys: false });
      continue;
    }
    switch (r.type) {
      case "tool_execution_start": {
        const args = rpcArgsText(r);
        const item = { t: at, ic: "wrench", tone: "slate", text: `ran ${r.toolName || "tool"}: ${firstLine(args, 90)}`, detail: args, sys: false };
        tools.set(r.toolCallId, item); open.set(r.toolCallId, `${r.toolName || "tool"}: ${firstLine(args, 40)}`); items.push(item);
        break;
      }
      case "tool_execution_end": {
        const out = (r.result?.content || []).map((b) => b.text || "").join("\n").trim() || String(r.result || "");
        const item = tools.get(r.toolCallId);
        if (item) { item.text += ` → ${firstLine(out, 60)}`; item.detail = `${item.detail}\n\n→ ${out}`.trim(); }
        else items.push({ t: at, ic: "check", tone: "slate", text: `result: ${firstLine(out, 110)}`, detail: out, sys: false });
        open.delete(r.toolCallId);
        break;
      }
      case "message_end": {
        const m = r.message || {};
        if (m.role !== "assistant") break;
        // Only real text blocks — thinking blobs are encrypted and toolCall
        // blocks duplicate tool_execution_start lines.
        const txt = (m.content || []).filter((b) => b.type === "text").map((b) => b.text || "").join("\n").trim();
        if (txt) items.push({ t: at, ic: "chat", tone: "violet", text: `${label}: ${firstLine(txt, 150)}`, detail: txt, sys: false });
        break;
      }
      case "turn_start": thinking = true; break;
      case "turn_end": thinking = false; break;
      case "response": if (r.success === false) items.push({ t: at, ic: "alert", tone: "red", text: `command failed: ${firstLine(r.error || "?", 120)}`, sys: false }); break;
    }
  }
  const openTool = [...open.values()].at(-1) || null;
  if (thinking || busy) items.push({ t: items.at(-1)?.t || new Date().toISOString(), ic: "activity", tone: "violet", text: openTool ? `working: ${openTool}` : "thinking…", sys: false, live: true });
  return { items, thinking, busy, openTool };
}

const TX_POLL_MS = 2500;
const txBuffers = new Map(); // agentId -> {seq, lines}
async function refreshLiveTx(agentId) {
  let st = liveTx.get(agentId);
  if (st && Date.now() - st.at < TX_POLL_MS) return;
  st = st || { at: 0, items: [], thinking: false, busy: null, openTool: null, missing: false };
  st.at = Date.now(); liveTx.set(agentId, st);
  const buf = txBuffers.get(agentId) || { seq: 0, lines: [] };
  const res = await getJSON(`/api/agents/${encodeURIComponent(agentId)}/stream?after=${buf.seq}`);
  if (!res) { st.missing = !buf.lines.length; return; }
  for (const item of res.records || []) {
    const wrapped = item.record || {};
    const r = wrapped.record || wrapped;
    // Deltas are noise for the transcript (thinking is encrypted); turn/tool/message ends carry the story.
    if (!r || r.type === "message_update" || r.type === "tool_execution_update") continue;
    buf.lines.push(JSON.stringify({ ...r, t: wrapped.t || item.t }));
  }
  buf.lines = buf.lines.slice(-TX_TAIL_LINES * 2);
  buf.seq = res.last_seq ?? buf.seq;
  txBuffers.set(agentId, buf);
  Object.assign(st, parseRpcFeed(buf.lines.join("\n"), agentId), { missing: false });
  const page = route[0] || "overview";
  if (page === "main" || page === "overview") render();
}

// Minimal markdown: headings, lists, **bold**, `code`. Everything is escaped first.
function mdLite(src) {
  const inline = (s) => esc(s).replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
  let html = "", list = false;
  for (const line of String(src).split("\n").slice(0, 200)) {
    const h = line.match(/^(#{1,3})\s+(.*)/);
    const li = line.match(/^\s*[-*]\s+(.*)/);
    if (h || !li) { if (list) { html += "</ul>"; list = false; } }
    if (h) { html += `<div class="md-h">${inline(h[2])}</div>`; continue; }
    if (li) { if (!list) { html += "<ul class='md-ul'>"; list = true; } html += `<li>${inline(li[1])}</li>`; continue; }
    if (line.trim()) html += `<p class="md-p">${inline(line)}</p>`;
  }
  return html + (list ? "</ul>" : "");
}

let storyPinned = true;
let storyScroll = 0;
let showSys = false;
let mainCtx = { launch: null, mainId: null };

function agentActivity(a) {
  for (let i = a.events.length - 1; i >= 0; i--) {
    const e = a.events[i];
    const p = e.payload || {};
    switch (e.kind) {
      case "report": case "finding": return { t: e.t, s: `reported: ${firstLine(p.text || p.title, 60)}` };
      case "candidate_submitted": return { t: e.t, s: `submitted ${shortExp(p.exp_id)} for judging` };
      case "verdict": return { t: e.t, s: `${p.pass ? "verified" : "rejected"} ${shortExp(p.exp_id)}` };
      case "experiment_started": return { t: e.t, s: `running ${shortExp(p.exp_id)} (${gpuKey(e.gpu_type)})` };
      case "experiment_finished": continue;
      case "main_steer": case "nudge": if (p.by === "main_agent") return { t: e.t, s: `steered: ${firstLine(p.message, 50)}` }; continue;
      case "agent_finished": return { t: e.t, s: "finished" };
      case "agent_killed": return { t: e.t, s: `killed — ${firstLine(p.reason, 40)}` };
      case "progress": {
        const mins = Math.round((p.turn_age_s || 0) / 60);
        return { t: e.t, s: p.activity ? firstLine(p.activity, 60) : `working · turn ${p.turn ?? "?"} · ${mins}m in` };
      }
      case "idea": return { t: e.t, s: `idea: ${firstLine(p.title, 60)}` };
      case "agent_spawned": return { t: e.t, s: "spawned" };
    }
  }
  return null;
}
const shortExp = (id) => { const s = String(id || ""); const m = s.match(/a\d+-g\d+-\d+(-[\w.-]+)$/); return m ? m[1].slice(1) : s.slice(-24); };
const directionOf = (a) => a.events.find((e) => e.kind === "agent_spawned")?.payload?.direction;
function spawnCtx(launchId) {
  const ctx = { spawnTitle: {}, spawnBrief: {} };
  for (const e of S.events) {
    if (e.kind !== "main_spawn" || (launchId && !(e.agent_id || "").startsWith(launchId))) continue;
    ctx.spawnTitle[slugOf(e.payload?.title)] = e.payload?.title;
    ctx.spawnBrief[slugOf(e.payload?.title)] = e.payload?.brief;
  }
  return ctx;
}
function agentTitle(a, ctx, model) {
  if (IS_MAIN(a.id)) return `Director (${prettyModel(model)})`;
  return ctx.spawnTitle[slugOf(directionOf(a))] || humanizeSlug(directionOf(a)) || a.idea?.title || `${a.mode} agent`;
}

function pageMain() {
  const launches = launchList();
  const sel = route[1] && launches.some((l) => l.id === route[1]) ? route[1] : launches.at(-1)?.id;
  const lev = sel ? S.events.filter((e) => eventLaunch(e, launches) === sel) : [];
  const launch = launches.find((l) => l.id === sel) || null;
  const mainId = launch?.mainId || null;
  if (selectedSession !== "__main" && !(sel && selectedSession.startsWith(sel + "-"))) selectedSession = "__main";
  const lags = [...S.agents.values()].filter((a) => sel && a.id.startsWith(sel + "-") && a.id !== mainId);
  const main = mainId ? S.agents.get(mainId) : null;
  const order = (a) => a.status === "running" ? 0 : a.status === "finished" ? 1 : 2;
  lags.sort((x, y) => order(x) - order(y) || x.id.localeCompare(y.id));

  // spawn title/brief per direction slug (fold main_spawn into agent_spawned lines)
  const ctx = spawnCtx(sel);
  const running = lags.filter((a) => a.status === "running").length;
  const reports = lev.filter((e) => ["report", "finding", "candidate_submitted", "verdict"].includes(e.kind) && !(e.kind === "finding" && e.payload?.kind === "goal_check")).length;
  const actions = lev.filter((e) => ["main_spawn", "main_steer", "main_kill", "main_verify"].includes(e.kind) || (e.kind === "nudge" && e.payload?.by === "main_agent") || (e.kind === "agent_spawned" && e.payload?.role !== "main")).length;

  const model = lev.find((e) => e.kind === "agent_spawned" && e.payload?.role === "main")?.payload?.model;
  const stx = mainId ? liveTx.get(mainId) : null;
  const mainStatus = !main ? "GA orchestrator"
    : main.status !== "running" ? main.status
    : !stx ? "connecting"
    : stx.missing ? "down"
    : stx.openTool ? `working: ${stx.openTool}`
    : stx.thinking || stx.busy ? "working: thinking"
    : "waiting for reports";
  const statusTone = { running: "b-running", finished: "b-finished", killed: "b-killed", working: "b-running", down: "b-killed", connecting: "b-neutral", "waiting for reports": "b-violet" };
  const lastMainAct = lev.filter((e) => e.agent_id === mainId || ["main_spawn", "main_steer", "main_kill", "main_verify"].includes(e.kind)).at(-1)?.t;

  const agentItem = (a) => {
    const act = agentActivity(a);
    const title = agentTitle(a, ctx, model);
    const dot = a.status === "running" ? `<span class="dot live${a.activeGpu ? " pulse" : ""}"></span>` : a.status === "killed" ? `<span class="dot" style="background:var(--red)"></span>` : `<span class="dot" style="background:var(--green)"></span>`;
    const actText = a.status === "running" && act ? act.s : a.status;
    const actTime = act ? ` · ${ago(act.t, S.now)}` : "";
    return `<div class="sl-item ${selectedSession === a.id ? "active" : ""}" data-session="${esc(a.id)}">${dot}<div class="sl-main"><span class="name">${esc(title)}</span><span class="sl-act">${esc(actText)}${actTime}</span>${loopChecklist(a.id, true)}</div><span class="id">${esc(a.id.split("-").at(-1))}</span></div>`;
  };
  const list = `
    <div class="sl-group">${icon("main")} Director</div>
    <div class="sl-item ${selectedSession === "__main" ? "active" : ""}" data-session="__main"><span class="dot live${mainStatus.startsWith("working") ? " pulse" : ""}"></span><div class="sl-main"><span class="name">Director${model ? ` (${esc(prettyModel(model))})` : ""}</span><span class="sl-act">${esc(mainStatus)}</span>${mainId ? loopChecklist(mainId, true) : ""}</div><span class="id">director</span></div>
    <div class="sl-group">${icon("agent")} Research agents <span class="faint">(${lags.length})</span></div>
    ${lags.map(agentItem).join("") || `<div class="faint" style="padding:8px 12px">no agents in this launch</div>`}`;

  const storyPane = (items, empty) => {
    const shown = items.filter((i) => !i.sys);
    const sysCount = items.length - shown.length;
    return `<div class="story-bar"><label class="sys-toggle"><input type="checkbox" id="sys-toggle"${showSys ? " checked" : ""}> Show system events <span class="faint">(${sysCount} hidden)</span></label></div>
      <div id="story-body" class="story-body">${(showSys ? items : shown).map(storyMsg).join("") || `<div class="empty">${empty}</div>`}</div>
      <button type="button" class="latest-pill" id="latest-pill" hidden>↓ Latest</button>`;
  };

  let head, body;
  if (selectedSession === "__main") {
    head = `<div><div style="font-weight:600">Director${model ? ` · ${esc(prettyModel(model))}` : ""}</div><div class="muted small">${esc(sel || "")} · runs the same research loop; its Research step creates and closes tasks${lastMainAct ? ` · active ${ago(lastMainAct, S.now)}` : ""}</div></div>
      <div class="sv-meta"><span class="pill">${icon("activity")} ${running} running · ${reports} reports · ${actions} actions</span>
      <span class="badge ${statusTone[mainStatus.split(":")[0]] || "b-neutral"}"><span class="dot"></span>${esc(mainStatus)}</span></div>`;
    const txItems = stx && !stx.missing ? stx.items.filter((i) => !i.live || main?.status === "running") : [];
    const story = lev.map((e) => storyLine(e, ctx)).filter(Boolean).concat(txItems).sort((a, b) => a.t < b.t ? -1 : 1).slice(-140);
    body = storyPane(story, stx?.missing ? "orchestrator transcript unavailable" : "nothing yet");
  } else {
    const a = S.agents.get(selectedSession);
    const atx = a ? liveTx.get(a.id) : null;
    const liveSub = atx?.missing ? " · transcript unavailable" : atx?.openTool ? ` · ${atx.openTool}` : atx?.thinking || atx?.busy ? " · working" : "";
    head = a ? `<div><div style="font-weight:600;display:flex;gap:8px;align-items:center">${esc(a.id)} ${statusBadge(a)}</div><div class="muted small">${esc(agentTitle(a, ctx, model))}${esc(liveSub)}</div></div><span class="pill">${fmtMoney(a.spent)}</span>` : "";
    const agentStory = a ? a.events.map((e) => storyLine(e, ctx)).filter(Boolean).concat(atx && !atx.missing ? atx.items.filter((i) => !i.live || a.status === "running") : []).sort((x, y) => x.t < y.t ? -1 : 1).slice(-140) : [];
    body = a ? storyPane(agentStory, "no transcript yet") : "";
  }
  mainCtx = { launch: sel, mainId };
  const viewId = selectedSession === "__main" ? mainId : selectedSession;
  const picker = launches.length > 1 ? `<div class="launch-picker">${launches.map((l) => `<a class="tag ${l.id === sel ? "on" : ""}" href="#main/${l.id}">${esc(launchName(l.id))} <b>${fmtTime(l.started)}</b></a>`).join("")}</div>` : "";
  return `<div class="page-head"><div><h1>Main agent</h1><p>What the director is doing, and where each researcher is in the research loop</p></div>${picker}</div>
    <div class="sessions"><div class="card session-list">${list}</div><div class="card session-view"><div class="sv-head">${head}</div>${viewId ? `<div class="sv-loop">${loopChecklist(viewId, false)}</div>` : ""}<div class="sv-body">${body}</div>${viewId ? steerBox(viewId) : ""}</div></div>`;
}

let steerDraft = "";
let steerFocused = false;
let steerSending = false;
function steerBox(agentId) {
  return `<form class="steer" id="steer-form" data-steer="${esc(agentId)}"><input id="steer-input" type="text" autocomplete="off" placeholder="Message ${esc(IS_MAIN(agentId) ? "the director" : agentId)} — it arrives as a steer mid-turn"${steerSending ? " disabled" : ""}><button type="submit"${steerSending ? " disabled" : ""}>${steerSending ? "Sending…" : "Send"}</button></form>`;
}
async function sendSteer(agentId, text) {
  steerSending = true; render();
  const ok = await postJSON(`/api/agents/${encodeURIComponent(agentId)}/messages`, { text, from: "operator" });
  steerSending = false;
  if (ok) { steerDraft = ""; storyPinned = true; }
  render();
  if (!ok) document.getElementById("steer-input")?.classList.add("err");
}

function pageFindings() {
  const types = ["all", "promoted", "pass", "finding", "fail"];
  const counts = Object.fromEntries(types.map((t) => [t, t === "all" ? S.findings.length : S.findings.filter((f) => f.type === t).length]));
  const rows = S.findings.filter((f) => findingFilter === "all" || f.type === findingFilter);
  const label = { all: "All", promoted: "Picks", pass: "Verified", finding: "Findings", fail: "Rejected" };
  return `<div class="page-head"><div><h1>Findings & efforts</h1><p>What the population has learned, and every orchestrator verdict</p></div></div>
  <div class="grid-stats">
    ${statCard("crown", "Picks", counts.promoted, "times the lead changed")}
    ${statCard("check", "Verified", counts.pass, "orchestrator verdicts")}
    ${statCard("x", "Rejected", counts.fail, "orchestrator verdicts")}
    ${statCard("bulb", "Findings", counts.finding, "reported by agents")}
    ${statCard("flask", "Experiments", S.experiments, fmtMoney(S.spent) + " spent")}
  </div>
  <div class="filter-tags">${types.map((t) => `<span class="tag ${findingFilter === t ? "on" : ""}" data-filter="${t}">${label[t]}<b>${counts[t]}</b></span>`).join("")}</div>
  <div class="card"><table class="t"><thead><tr><th style="width:110px">Type</th><th>Summary</th><th style="width:120px">Agent</th><th style="width:220px">Idea</th><th style="width:110px">When</th></tr></thead><tbody>
  ${rows.map((f) => { const [cls, lbl] = FINDING_BADGE[f.type]; const a = S.agents.get(f.agent);
    return `<tr class="click" data-agent="${esc(f.agent)}" data-find="${esc(f.t)}"><td><span class="badge ${cls}"><span class="dot"></span>${lbl}</span></td><td><div style="font-weight:600">${esc(f.title)}</div><div class="muted small">${esc(mdPlain(f.text))}</div></td><td class="mono small">${esc(f.agent)}</td><td class="small">${esc(a?.idea?.title || "")}</td><td class="muted small">${fmtTime(f.t)}</td></tr>`; }).join("") || `<tr><td colspan="5" class="empty">nothing yet</td></tr>`}
  </tbody></table></div>`;
}

// ---------- lineage graph ----------
const ZOOM_RANGE = [0.2, 2];
const WHEEL_ZOOM_STEP = Math.log2(1.12);
const WHEEL_GESTURE_GAP_MS = 150;
const NODE_W = 292, NODE_H = 186, COL_GAP = 130, ROW_GAP = 30;
const D_COLS = 4, D_GAP = 44, D_ROOT_GAP = 110, D_ROW_GAP = 96, ORCH_W = 340;
let pickedLaunch = null;
function lineageLaunchPick(launches) {
  if (pickedLaunch && launches.some((l) => l.id === pickedLaunch)) return pickedLaunch;
  return [...launches].reverse().find((l) => l.mainId)?.id || launches.at(-1)?.id || null;
}
const lineageAgents = (launchId) => [...S.agents.values()].filter((a) => a.id.startsWith(launchId + "-"));

function pageLineageShell(sel, launches, mode) {
  const picks = launches.length > 1 ? `<div class="row launch-picks">${launches.map((l) => `<span class="tag ${l.id === sel?.id ? "on" : ""}" data-launchpick="${l.id}">${esc(launchName(l.id))}${l.mainId ? " · director" : ""}</span>`).join("")}</div>` : "";
  const statusRow = `<div class="row"><span><span class="badge b-running"><span class="dot"></span>running</span></span><span><span class="badge b-finished"><span class="dot"></span>finished</span></span><span><span class="badge b-killed"><span class="dot"></span>killed</span></span>${mode === "director" ? `<span><span class="node-ico running" style="width:20px;height:20px">${icon("main")}</span>orchestrator</span>` : `<span><span class="badge b-champion"><span class="dot"></span>pick</span></span>`}</div>`;
  const edgeRow = mode === "director"
    ? `<div class="row"><span><i class="ln" style="border-color:var(--edge-child)"></i>spawned</span><span><i class="ln" style="border-color:var(--edge-crossover);border-top-style:dashed"></i>steered / continued</span><span>${icon("doc")} reports</span><span>${icon("findings")} findings</span><span>${gpuChip("L4")}${gpuChip("L40S")}${gpuChip("A100")}${gpuChip("H100")}</span></div>`
    : `<div class="row"><span><i class="ln" style="border-color:var(--edge-child)"></i>child</span><span><i class="ln" style="border-color:var(--edge-crossover);border-top-style:dashed"></i>crossover</span><span><i class="ln" style="border-color:var(--edge-best)"></i>path to pick</span><span>${gpuChip("L4")}${gpuChip("L40S")}${gpuChip("A100")}${gpuChip("H100")}</span></div>`;
  const sub = mode === "director"
    ? "The director and every researcher on its tasks — reports and findings show up as badges"
    : "Every research agent, what it is testing, the GPUs it used, and who it descends from";
  return `<div class="page-head"><div><h1>Lineage</h1><p>${sub}</p></div><span class="pill">${icon("graph")} drag or swipe to pan · pinch or wheel to zoom</span></div>
  <div class="graph-shell" id="gshell">
    <div class="legend">${statusRow}${edgeRow}${picks}</div>
    <div class="zoom">
      <button type="button" data-z="1.2" aria-label="Zoom in">+</button>
      <button type="button" data-z="${1 / 1.2}" aria-label="Zoom out">−</button>
      <button type="button" data-z="fit" aria-label="Fit all nodes">⤢</button>
    </div>
    <div class="graph-canvas" id="gcanvas"><div class="graph-edges"></div><div class="graph-nodes"></div></div>
  </div>`;
}
function layout(heights, ags) {
  const cols = new Map();
  for (const a of ags) { if (!cols.has(a.gen)) cols.set(a.gen, []); cols.get(a.gen).push(a); }
  const pos = new Map();
  const gens = [...cols.keys()].sort((a, b) => a - b);
  for (const g of gens) {
    const col = cols.get(g);
    const anchor = (a) => { const ps = a.parents.map((p) => pos.get(p)).filter(Boolean); return ps.length ? ps.reduce((s, p) => s + p.y, 0) / ps.length : 0; };
    col.sort((a, b) => anchor(a) - anchor(b) || (a.spawned || "").localeCompare(b.spawned || ""));
    let yy = 0;
    for (const a of col) { const want = Math.max(yy, anchor(a)); pos.set(a.id, { x: g * (NODE_W + COL_GAP), y: want }); yy = want + Math.max(NODE_H, heights.get(a.id)) + ROW_GAP; }
  }
  return { pos, gens };
}
function championPath(ags) {
  const path = new Set(); const ids = new Set(ags.map((a) => a.id));
  let cur = ids.has(S.champion) ? S.champion : null;
  while (cur && !path.has(cur)) { path.add(cur); const a = S.agents.get(cur); if (!a || !a.parents.length) break;
    cur = a.parents.map((p) => S.agents.get(p)).filter(Boolean).sort((x, y) => (y.best ?? 0) - (x.best ?? 0))[0]?.id; }
  return path;
}
function nodeContents(a) {
  const champ = a.id === S.champion;
  const gpus = Object.entries(a.gpus).sort((x, y) => y[1] - x[1]).map(([g, n]) => gpuChip(g, n)).join("");
  const live = a.activeGpu ? `<span class="badge b-running pulse">${icon("gpu")} on ${esc(gpuKey(a.activeGpu))}</span>` : "";
  const displayId = a.id.replace(/^.+-(a\d+-g\d+-\d+)$/, "$1");
  return `<div class="node-top"><div class="node-ico ${champ ? "champion" : esc(a.status)}">${icon(champ ? "crown" : "agent")}</div>
      <div class="node-kind">${champ ? "Best result" : a.mode === "crossover" ? "Crossover agent" : a.mode === "child" ? "Child agent" : "Seed agent"}</div>
      ${statusBadge(a)}<span class="node-id" title="${esc(a.id)}">${esc(displayId)}</span></div>
    <div class="node-idea">${icon("bulb")} ${esc(a.idea?.title || "forming a hypothesis…")}</div>
    <div class="node-chips">${a.skills.map((s) => `<span class="chip">${icon("spark")}${esc(s)}</span>`).join("") || `<span class="chip faint">no skills</span>`}</div>
    <div class="node-foot">${gpus || `<span class="faint small">no GPU runs yet</span>`}${live}<span class="score">${a.passes}✓ · ${a.wins} wins · ${fmtMoney(a.spent)}</span></div>`;
}

function drawGraph() {
  const canvas = document.getElementById("gcanvas");
  const launches = launchList();
  const selId = lineageLaunchPick(launches);
  const sel = launches.find((l) => l.id === selId);
  const ags = selId ? lineageAgents(selId) : [...S.agents.values()];
  const main = (sel?.mainId && S.agents.get(sel.mainId)) || ags.find((a) => IS_MAIN(a.id));
  if (main) { drawDirector(canvas, main, ags.filter((a) => a !== main), selId); return; }
  drawGA(canvas, ags);
}

function joinNodes(canvas, all, contentsOf, extraCls) {
  const nodes = d3Graph.select(canvas.querySelector(".graph-nodes"))
    .selectAll(".node")
    .data(all, (agent) => agent.id)
    .join((enter) => enter.append("div").attr("data-agent", (agent) => agent.id));
  nodes.each(function (agent) {
    const status = agent.id === S.champion ? "champion" : agent.status;
    const entering = !seenNodes.has(agent.id) || this.classList.contains("enter");
    this.className = `node ${status}${extraCls ? " " + extraCls(agent) : ""}${entering ? " enter" : ""}`;
    seenNodes.add(agent.id);
    const contents = contentsOf(agent);
    if (contents === this.graphContents) return;
    this.innerHTML = contents;
    this.graphContents = contents;
  });
  return nodes;
}
const edgeMarkers = `<defs>${["g", "v", "a"].map((id) => `<marker id="arr-${id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="${{ g: "var(--edge-child)", v: "var(--edge-crossover)", a: "var(--edge-best)" }[id]}"/></marker>`).join("")}</defs>`;

// Director mode: orchestrator root on top, spawned agents in a centered grid below.
function drawDirector(canvas, main, subs, launchId) {
  const ctx = spawnCtx(launchId);
  const model = S.events.find((e) => e.kind === "agent_spawned" && e.agent_id === main.id)?.payload?.model;
  const instr = new Map();
  for (const e of S.events) {
    const p = e.payload || {};
    let t = null;
    if (["main_steer", "main_kill", "continue"].includes(e.kind)) t = p.agent_id;
    else if (e.kind === "nudge") t = e.agent_id;
    else if (e.kind === "operator_steer") t = p.target === "main" ? null : p.target;
    if (t && t.startsWith(launchId + "-") && !IS_MAIN(t)) instr.set(t, (instr.get(t) || 0) + 1);
  }
  const repOf = (a) => a.events.filter((e) => e.kind === "report").length;
  const findOf = (a) => a.events.filter((e) => e.kind === "finding" && e.payload?.kind !== "goal_check").length;
  const steerTotal = [...instr.values()].reduce((s, n) => s + n, 0);
  const repTotal = subs.reduce((s, a) => s + repOf(a), 0);
  const expTotal = subs.reduce((s, a) => s + a.experiments.length, 0);

  subs.sort((x, y) => (x.status === "running" ? 0 : 1) - (y.status === "running" ? 0 : 1) || x.id.localeCompare(y.id));

  const orchContents = () => `<div class="node-top"><div class="node-ico ${esc(main.status)}">${icon("main")}</div>
      <div class="node-kind">Director</div>${statusBadge(main)}<span class="node-id" title="${esc(main.id)}">${esc(prettyModel(model))}</span></div>
    <div class="node-idea">Directs ${subs.length} agents — spawns directions, steers runs, reads reports, submits candidates</div>
    <div class="node-chips"><span class="chip">${icon("agent")} ${subs.length} agents</span><span class="chip">${icon("swap")} ${steerTotal} steers</span><span class="chip">${icon("doc")} ${repTotal} reports</span><span class="chip">${icon("flask")} ${expTotal} experiments</span></div>
    <div class="node-foot"><span class="score">${fmtMoney(main.spent)}</span></div>`;

  const subContents = (a) => {
    const num = a.id.match(/(\d+)$/)?.[1];
    const rep = repOf(a), fnd = findOf(a), n = instr.get(a.id) || 0;
    const gpus = Object.entries(a.gpus).sort((x, y) => y[1] - x[1]).map(([g, k]) => gpuChip(g, k)).join("");
    const live = a.activeGpu ? `<span class="badge b-running pulse">${icon("gpu")} on ${esc(gpuKey(a.activeGpu))}</span>` : "";
    const act = agentActivity(a);
    const badges = [rep ? `<span class="chip">${icon("doc")} ${rep} report${rep > 1 ? "s" : ""}</span>` : "", fnd ? `<span class="chip">${icon("findings")} ${fnd} finding${fnd > 1 ? "s" : ""}</span>` : "", a.experiments.length ? `<span class="chip">${icon("flask")} ${a.experiments.length} exp</span>` : "", n ? `<span class="chip">${icon("swap")} ${n} instr</span>` : ""].join("");
    return `<div class="node-top"><div class="node-ico ${esc(a.status)}">${icon("agent")}</div>
        <div class="node-kind">Agent ${num ? Number(num) : "?"}</div>${statusBadge(a)}<span class="node-id" title="${esc(a.id)}">${esc(a.id.replace(/^.+-/, ""))}</span></div>
      <div class="node-idea">${esc(agentTitle(a, ctx, null))}</div>
      <div class="node-chips">${badges || `<span class="chip faint">no output yet</span>`}</div>
      <div class="node-foot">${gpus}${live}<span class="score">${act ? ago(act.t, S.now) + " · " : ""}${fmtMoney(a.spent)}</span></div>`;
  };

  const nodes = joinNodes(canvas, [main, ...subs], (a) => (a === main ? orchContents() : subContents(a)), (a) => (a === main ? "orch" : ""));
  const heights = new Map(nodes.nodes().map((node) => [node.dataset.agent, node.offsetHeight]));

  const pos = new Map();
  const cols = Math.max(1, Math.min(subs.length, D_COLS));
  const cx = (cols * NODE_W + (cols - 1) * D_GAP) / 2;
  pos.set(main.id, { x: cx - ORCH_W / 2, y: 0 });
  let y = (heights.get(main.id) || 130) + D_ROOT_GAP;
  for (let i = 0; i < subs.length; i += cols) {
    const row = subs.slice(i, i + cols);
    let x = cx - (row.length * NODE_W + (row.length - 1) * D_GAP) / 2;
    let rowH = 0;
    for (const a of row) { pos.set(a.id, { x, y }); x += NODE_W + D_GAP; rowH = Math.max(rowH, heights.get(a.id) || 160); }
    y += rowH + D_ROW_GAP;
  }
  nodes.each(function (agent) { const p = pos.get(agent.id); this.style.left = `${p.x}px`; this.style.top = `${p.y}px`; });

  const root = pos.get(main.id), rh = heights.get(main.id) || 0;
  let edges = "";
  for (const a of subs) {
    const t = pos.get(a.id);
    const x1 = root.x + ORCH_W / 2, y1 = root.y + rh, x2 = t.x + NODE_W / 2, y2 = t.y;
    const my = (y1 + y2) / 2, mx = (x1 + x2) / 2;
    edges += `<path d="M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2 - 4}" fill="none" stroke="var(--edge-child)" stroke-width="2" marker-end="url(#arr-g)" opacity=".8"/>`;
    const n = instr.get(a.id) || 0;
    if (n) edges += `<path d="M${x1 + 10},${y1} C${x1 + 10},${my} ${x2 + 10},${my} ${x2 + 10},${y2 - 4}" fill="none" stroke="var(--edge-crossover)" stroke-width="1.6" stroke-dasharray="5 5" marker-end="url(#arr-v)" opacity=".85"/><text x="${mx + 12}" y="${my + 14}" class="edge-lbl">steer ×${n}</text>`;
  }
  canvas.querySelector(".graph-edges").innerHTML = `<svg class="edges" width="10" height="10">${edgeMarkers}${edges}</svg>`;
  if (!canvas.style.transform) mountLineageViewport(canvas);
}

function drawGA(canvas, ags) {
  const nodes = joinNodes(canvas, ags, nodeContents);
  const heights = new Map(nodes.nodes().map((node) => [node.dataset.agent, node.offsetHeight]));
  const { pos, gens } = layout(heights, ags);
  nodes.each(function (agent) {
    const { x, y } = pos.get(agent.id);
    this.style.left = `${x}px`;
    this.style.top = `${y}px`;
  });
  const cpath = championPath(ags);
  let edges = "";
  for (const a of ags) {
    const to = pos.get(a.id); if (!to) continue;
    for (const pid of a.parents) {
      const from = pos.get(pid); if (!from) continue;
      const x1 = from.x + NODE_W, y1 = from.y + heights.get(pid) / 2;
      const x2 = to.x, y2 = to.y + heights.get(a.id) / 2, mx = (x1 + x2) / 2;
      const onPath = cpath.has(a.id) && cpath.has(pid);
      const cross = a.parents.length > 1;
      const stroke = onPath ? "var(--edge-best)" : cross ? "var(--edge-crossover)" : "var(--edge-child)";
      edges += `<path d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2 - 6},${y2}" fill="none" stroke="${stroke}" stroke-width="${onPath ? 3 : 1.8}" ${cross && !onPath ? 'stroke-dasharray="6 5"' : ""} marker-end="url(#arr-${onPath ? "a" : cross ? "v" : "g"})" opacity="${onPath ? 1 : 0.85}"/>`;
      if (pid === a.parents[0]) edges += `<text x="${mx}" y="${(y1 + y2) / 2 - 6}" text-anchor="middle" class="edge-lbl" fill="${stroke}">${cross ? "crossover" : "child"}</text>`;
    }
  }
  const labels = gens.map((g) => `<div class="gen-label" style="left:${g * (NODE_W + COL_GAP)}px;top:-34px">${g === 0 ? "Generation 0 · seeds" : "Generation " + g}</div>`).join("");
  canvas.querySelector(".graph-edges").innerHTML = `<svg class="edges" width="10" height="10">${edgeMarkers}${edges}</svg>${labels}`;
  if (pos.size && !canvas.style.transform) mountLineageViewport(canvas);
}

function isTrackpadPan(event) {
  if (event.deltaMode !== WheelEvent.DOM_DELTA_PIXEL) return false;
  if (event.deltaX) return true;
  if (!event.deltaY) return false;
  // WheelEvent has no device type. Discrete wheels usually report standardized ticks.
  const ticks = Math.abs(event.wheelDeltaY) / 120;
  const pixels = Math.abs(event.deltaY);
  const discreteTicks = ticks > 0 && Number.isInteger(ticks);
  return !discreteTicks && pixels % 100 !== 0 && pixels % 120 !== 0;
}

function mountLineageViewport(canvas) {
  const shell = d3Graph.select(canvas.parentElement);
  const viewport = shell.node();
  const controls = ".zoom, .legend";
  const zoom = d3Graph.zoom()
    .scaleExtent(ZOOM_RANGE)
    .clickDistance(5)
    .filter((event) => {
      if (event.target.closest(controls)) return false;
      if (event.type === "wheel") return true;
      return !event.ctrlKey && !event.button;
    })
    .wheelDelta((event) => {
      if (event.ctrlKey) return -event.deltaY / (100 * Math.LN2);
      return -Math.sign(event.deltaY) * WHEEL_ZOOM_STEP;
    })
    .on("zoom", ({ transform }) => {
      canvas.style.transform = `translate(${transform.x}px, ${transform.y}px) scale(${transform.k})`;
    });

  const animate = () => shell.transition().duration(matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 250);
  const fit = (target) => {
    const cards = [...canvas.querySelectorAll(".node")];
    if (!cards.length) return;
    const left = Math.min(...cards.map((card) => card.offsetLeft));
    const top = Math.min(...cards.map((card) => card.offsetTop)) - 34;
    const width = Math.max(...cards.map((card) => card.offsetLeft + card.offsetWidth)) - left;
    const height = Math.max(...cards.map((card) => card.offsetTop + card.offsetHeight)) - top;
    const insetTop = viewport.querySelector(".legend").offsetHeight + 32;
    const availableWidth = Math.max(1, viewport.clientWidth - 88);
    const availableHeight = Math.max(1, viewport.clientHeight - insetTop - 24);
    const scale = Math.min(1.15, availableWidth / width, availableHeight / height);
    // Keep very wide or tall populations within reach of Fit.
    zoom.scaleExtent([Math.min(ZOOM_RANGE[0], scale), ZOOM_RANGE[1]]);
    const x = 64 + (availableWidth - width * scale) / 2 - left * scale;
    const y = insetTop + (availableHeight - height * scale) / 2 - top * scale;
    target.call(zoom.transform, d3Graph.zoomIdentity.translate(x, y).scale(scale));
  };

  let lastWheelAt = -Infinity;
  let panning = false;
  shell.call(zoom)
    .on("dblclick.zoom", null)
    .on("wheel.pan", (event) => {
      if (event.target.closest(controls)) return;
      event.preventDefault();
      if (event.ctrlKey) return;
      // Keep momentum events in the same mode even when a delta looks like a wheel tick.
      if (event.timeStamp - lastWheelAt > WHEEL_GESTURE_GAP_MS) panning = isTrackpadPan(event);
      lastWheelAt = event.timeStamp;
      if (!panning) return;
      event.stopImmediatePropagation();
      const { k } = d3Graph.zoomTransform(viewport);
      shell.call(zoom.translateBy, -event.deltaX / k, -event.deltaY / k);
    }, { capture: true, passive: false })
    .on("click.lineage", (event) => {
      const node = event.target.closest(".node");
      if (node) openDrawer(node.dataset.agent);
    });
  shell.selectAll(".zoom button").on("click", (event) => {
    const action = event.currentTarget.dataset.z;
    if (action === "fit") fit(animate());
    else animate().call(zoom.scaleBy, Number(action));
  });
  fit(shell);
}

// ---------- drawer (agent detail, director mode) ----------
function openDrawer(id, findT) {
  const a = S.agents.get(id); if (!a) return;
  const d = document.getElementById("drawer");
  const isMain = IS_MAIN(id);
  const launchId = a.id.match(LAUNCH_ID)?.[1] || null;
  const ctx = spawnCtx(launchId);
  const model = S.events.find((e) => e.kind === "agent_spawned" && e.agent_id === id)?.payload?.model;
  const num = a.id.match(/(\d+)$/)?.[1];
  const title = isMain ? `Director${model ? ` · ${prettyModel(model)}` : ""}` : `Agent ${num ? Number(num) : "?"} — ${agentTitle(a, ctx, model)}`;
  const brief = ctx.spawnBrief[slugOf(directionOf(a))] || null;
  const act = agentActivity(a);

  const detail = (label, body, open) => `<details class="drawer-report"${open ? " open" : ""}><summary>${label}</summary><div class="md">${mdLite(body)}</div></details>`;
  const secs = [];

  secs.push(`<div class="sec"><h4>Status</h4><div style="display:flex;gap:10px;align-items:center">${statusBadge(a)}<span class="muted small">${act ? esc(act.s) + " · " + ago(act.t, S.now) : "no activity yet"}</span><span class="pill" style="margin-left:auto">${fmtMoney(a.spent)}</span></div></div>`);

  if (brief) secs.push(`<div class="sec"><h4>Brief</h4><div class="md">${mdLite(brief)}</div></div>`);

  if (isMain) {
    const launches = launchList();
    const decisions = S.events.filter((e) => ["main_spawn", "main_steer", "main_kill", "main_verify"].includes(e.kind) && (!launchId || eventLaunch(e, launches) === launchId)).slice(-12).reverse();
    if (decisions.length) secs.push(`<div class="sec"><h4>Decisions</h4>${decisions.map((e) => {
      const p = e.payload || {};
      const line = { main_spawn: `spawned a direction — ${p.title || ""}`, main_steer: `steered ${p.agent_id || "?"}`, main_kill: `killed ${p.agent_id || "?"}`, main_verify: `asked to verify ${p.exp_id || ""}` }[e.kind] || e.kind;
      return detail(`${fmtTime(e.t)} · ${esc(line)}`, p.brief || p.message || p.reason || "", false);
    }).join("")}</div>`);
  }

  const reports = a.events.filter((e) => e.kind === "report" || (e.kind === "finding" && e.payload?.kind !== "goal_check")).slice().reverse();
  if (reports.length) secs.push(`<div class="sec"><h4>Reports</h4>${reports.map((e) => {
    const p = e.payload || {};
    return detail(`${fmtTime(e.t)} · ${esc(firstLine(p.title || p.text || p.summary, 90))}`, p.text || p.summary || p.title || "", findT === e.t);
  }).join("")}</div>`);

  const instructions = S.events.filter((e) => {
    const p = e.payload || {};
    if (e.kind === "main_steer" || e.kind === "main_kill" || e.kind === "continue") return p.agent_id === a.id;
    if (e.kind === "nudge") return e.agent_id === a.id;
    if (e.kind === "operator_steer") return p.target === a.id || p.agent_id === a.id || (isMain && p.target === "main");
    return false;
  }).slice().reverse();
  if (instructions.length) secs.push(`<div class="sec"><h4>Instructions received</h4>${instructions.map((e) => {
    const p = e.payload || {};
    const label = { main_steer: "steer", main_kill: "kill", continue: "continue", nudge: "nudge", operator_steer: "operator steer" }[e.kind] || e.kind;
    return detail(`${fmtTime(e.t)} · ${esc(label)} — ${esc(firstLine(p.message || p.reason, 80))}`, p.message || p.reason || "", false);
  }).join("")}</div>`);

  const open = [...S.open.values()].filter((o) => o.agent === a.id);
  const exps = open.map((o) => `<div class="feed-item" style="grid-template-columns:90px 1fr auto">${gpuChip(o.gpu)}<div class="small">running · ${ago(o.t, S.now)}</div><span class="when">${icon("activity")}</span></div>`)
    .concat(a.experiments.slice().reverse().map((x) => `<div class="feed-item" style="grid-template-columns:90px 1fr auto">${gpuChip(x.gpu)}<div class="small">${esc(shortExp(x.exp))} · ${esc(x.status || "")}</div><span class="when">${fmtMoney(x.cost)}</span></div>`)).join("");
  secs.push(`<div class="sec"><h4>Experiments</h4>${exps || `<div class="faint">no experiments yet</div>`}</div>`);

  d.innerHTML = `<div class="dh"><div class="node-ico ${esc(a.status)}">${icon(isMain ? "main" : "agent")}</div><div class="drawer-agent"><div style="font-weight:600">${esc(title)}</div><div class="muted small mono">${esc(a.id)}</div></div><button onclick="document.getElementById('drawer').classList.remove('open')">close</button></div>${secs.join("")}`;
  d.classList.add("open");
  if (findT) d.querySelector(".drawer-report[open]")?.scrollIntoView({ block: "start" });
}

function bind() {
  document.querySelectorAll("[data-session]").forEach((el) => (el.onclick = () => { selectedSession = el.dataset.session; render(); }));
  document.querySelectorAll("[data-filter]").forEach((el) => (el.onclick = () => { findingFilter = el.dataset.filter; render(); }));
  document.querySelectorAll("[data-agent]").forEach((el) => { if (!el.classList.contains("node")) el.onclick = () => openDrawer(el.dataset.agent, el.dataset.find); });
  const sb = document.getElementById("story-body");
  if (sb) {
    sb.scrollTop = storyPinned ? sb.scrollHeight : storyScroll;
    const pill = document.getElementById("latest-pill");
    if (pill) { pill.hidden = storyPinned; pill.onclick = () => { storyPinned = true; sb.scrollTop = sb.scrollHeight; pill.hidden = true; }; }
    sb.onscroll = () => {
      storyPinned = sb.scrollTop + sb.clientHeight >= sb.scrollHeight - 60;
      storyScroll = sb.scrollTop;
      if (pill) pill.hidden = storyPinned;
    };
  }
  const steerForm = document.getElementById("steer-form");
  const steerInput = document.getElementById("steer-input");
  if (steerForm && steerInput) {
    steerInput.value = steerDraft;
    if (steerFocused && !steerSending) { steerInput.focus(); steerInput.setSelectionRange(steerDraft.length, steerDraft.length); }
    steerInput.oninput = () => { steerDraft = steerInput.value; };
    steerInput.onfocus = () => { steerFocused = true; };
    steerInput.onblur = () => { steerFocused = false; };
    steerForm.onsubmit = (ev) => { ev.preventDefault(); const text = steerDraft.trim(); if (text && !steerSending) void sendSteer(steerForm.dataset.steer, text); };
  }
  const sysT = document.getElementById("sys-toggle");
  if (sysT) sysT.onchange = () => { showSys = sysT.checked; render(); };
  const page = route[0] || "overview";
  if (page === "main") {
    const id = selectedSession === "__main" ? mainCtx.mainId : selectedSession;
    if (id) void refreshLiveTx(id);
  } else if (page === "overview") {
    const latest = launchList().at(-1);
    if (latest?.mainId) void refreshLiveTx(latest.mainId);
  }
}

document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.getElementById("drawer").classList.remove("open"); });

const themePreference = window.matchMedia("(prefers-color-scheme: dark)");
const themeToggle = document.getElementById("theme-toggle");

function syncThemeButton() {
  const choice = document.documentElement.dataset.theme;
  themeToggle.setAttribute("aria-pressed", String(choice ? choice === "dark" : themePreference.matches));
}

themeToggle.addEventListener("click", () => {
  const chosen = themeToggle.getAttribute("aria-pressed") === "true" ? "light" : "dark";
  document.documentElement.dataset.theme = chosen;
  try {
    localStorage.setItem("zerosearch-theme", chosen);
  } catch {}
  syncThemeButton();
});
themePreference.addEventListener("change", syncThemeButton);
syncThemeButton();

render();
if (DEMO) void playDemo();
else if (FORCE_FIXTURE) void showFixture();
else void pollLab();

// Display-only: turn "<32-hex launch>-a0-g0-007[-exp-name]" into "Agent 7 › exp-name" in visible text.
// Attributes (data-agent, title, …) keep raw ids so lookups still work.
const LONG_ID = /\b[0-9a-f]{32}-a(\d+)-g(\d+)-(\d+)(?:-([A-Za-z0-9][\w.-]*))?/g;
const BARE_LAUNCH = /\b([0-9a-f]{8})[0-9a-f]{24}\b/g;
const prettyIds = (s) => s.replace(LONG_ID, (_, isl, gen, n, exp) => `Agent ${Number(n)}${exp ? " › " + exp : ""}`).replace(BARE_LAUNCH, "launch $1");
function prettifyTextNodes(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const next = prettyIds(node.nodeValue);
    if (next !== node.nodeValue) node.nodeValue = next;
  }
}
prettifyTextNodes(document.body);
new MutationObserver((muts) => {
  for (const m of muts) {
    if (m.type === "characterData") { const next = prettyIds(m.target.nodeValue); if (next !== m.target.nodeValue) m.target.nodeValue = next; continue; }
    for (const n of m.addedNodes) n.nodeType === 3 ? (n.nodeValue = prettyIds(n.nodeValue)) : n.nodeType === 1 && prettifyTextNodes(n);
  }
}).observe(document.body, { childList: true, subtree: true, characterData: true });
