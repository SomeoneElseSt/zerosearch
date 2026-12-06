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
const GPU_CAP = 8;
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
        S.findings.push({ type: p.pass ? "pass" : "fail", agent: id, t: e.t, title: p.pass ? "Passed the verifier" : "Rejected by the verifier", text: (p.exp_id || "") + (p.reason ? " · " + p.reason : ""), beats: p.beats_champion });
        break;
      case "promoted":
        S.champion = id; S.promotions.push({ t: e.t, agent: id, caption: p.caption || `${id} takes the lead`, level: p.level });
        S.findings.push({ type: "promoted", agent: id, t: e.t, title: p.caption || "New best result", text: `${p.exp_id || ""}${p.level ? " · level: " + p.level : ""}` });
        S.main.push(e); break;
      case "finding": a.findings.push({ t: e.t, text: p.text }); S.findings.push({ type: "finding", agent: id, t: e.t, title: p.title || "Finding", text: p.text || "" }); break;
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
  if (!S.champion && S.leaderboard[0]) S.champion = S.leaderboard[0].agent_id;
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
  };
  let changed = false;
  for (const [name, value] of Object.entries(incoming)) {
    if (!Array.isArray(value) || JSON.stringify(value) === JSON.stringify(store.snapshots[name])) continue;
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

const chartObserver = new ResizeObserver(([entry]) => drawChart(entry.target));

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

  chartObserver.disconnect();
  const el = document.getElementById("page");
  if (page === "main") el.innerHTML = pageMain();
  else if (page === "lineage") {
    if (!el.querySelector(".graph-shell")) el.innerHTML = pageLineageShell();
    drawGraph();
    return;
  } else if (page === "findings") el.innerHTML = pageFindings();
  else {
    const previousActivity = captureActivityScroll(el.querySelector(".activity-feed"));
    el.innerHTML = pageOverview();
    restoreActivityScroll(previousActivity, el.querySelector(".activity-feed"));
    const chart = el.querySelector(".chart-frame");
    drawChart(chart);
    chartObserver.observe(chart);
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
  const ags = [...S.agents.values()];
  const running = ags.filter((a) => a.status === "running").length;
  const champ = S.champion && S.agents.get(S.champion);
  const gpuSub = Object.entries(S.byGpu).map(([g, n]) => `${gpuChip(g)} <span>${n}</span>`).join(" ") || "no runs yet";
  return `
  <div class="page-head"><div><h1>Overview</h1><p>Population of research agents reconstructing San Francisco · live</p></div></div>
  <div class="grid-stats">
    ${statCard("agent", "Agents running", `${running}<small> / ${ags.length}</small>`, `<span style="color:var(--green)">${ags.filter((a) => a.status === "finished").length} finished</span><span style="color:var(--red)">${ags.filter((a) => a.status === "killed").length} killed</span>`)}
    ${statCard("gpu", "GPUs in use", `${S.gpuNow}<small> / ${GPU_CAP}</small>`, `<div class="bar" style="width:100%"><div style="width:${(100 * S.gpuNow) / GPU_CAP}%;background:var(--gpu-l40s)"></div></div>`)}
    ${statCard("flask", "Experiments", S.experiments, gpuSub)}
    ${statCard("check", "Verifier passes", `${S.passes}<small> / ${S.verdicts}</small>`, `${S.promotions.length} new bests`)}
    ${statCard("up", "Submitted", `${S.submitted}<small> / ${ags.length} agents</small>`, `${ags.filter((a) => a.submitted).length} agent(s) delivered`)}
    ${spentCard(S)}
  </div>
  <div class="card">
    <div class="card-head"><div class="card-title">${icon("trophy")} Best result so far</div><span class="muted small">a result counts when the verifier passes it on hidden tiles</span></div>
    <div class="chart-wrap">
      <div>
        <div class="muted small">Current best idea</div>
        <div class="big-number">${champ ? esc(champ.id) : "—"}</div>
        <div style="font-weight:500;margin-top:2px">${esc(champ?.idea?.title || "waiting for the first verified result")}</div>
        ${champ ? `<div class="node-chips" style="margin-top:10px">${champ.skills.map((s) => `<span class="chip">${icon("spark")}${esc(s)}</span>`).join("")}</div>` : ""}
        <div class="bar-row"><div class="lbl"><span>Matchups won</span><span class="mono">${champ ? champ.wins : 0}</span></div><div class="bar"><div style="width:${Math.min(100, (champ?.wins || 0) * 5)}%;background:var(--amber)"></div></div></div>
        <div class="bar-row"><div class="lbl"><span>Verifier passes</span><span class="mono">${champ ? champ.passes : 0}</span></div><div class="bar"><div style="width:${Math.min(100, (champ?.passes || 0) * 10)}%;background:var(--green)"></div></div></div>
        <div class="bar-row"><div class="lbl"><span>Spent</span><span class="mono">${fmtMoney(champ?.spent)} / $30</span></div><div class="bar"><div style="width:${Math.min(100, ((champ?.spent || 0) / 30) * 100)}%;background:var(--blue)"></div></div></div>
      </div>
      <div class="chart-frame">
        <div class="chart-caption">Results passed by the verifier (cumulative) <span class="chart-key">● New best</span></div>
        <div class="chart-plot"></div>
      </div>
    </div>
  </div>
  <div class="two-col overview-feeds">
    <div class="card"><div class="card-head"><div class="card-title" id="activity-heading">${icon("activity")} Activity</div><a class="muted small" href="#main">open main agent →</a></div>
      <div class="card-body activity-feed" role="region" aria-labelledby="activity-heading" tabindex="0">${feed(S.events.slice(-ACTIVITY_LIMIT).reverse())}</div></div>
    <div class="card"><div class="card-head"><div class="card-title" id="overview-findings-heading">${icon("findings")} Findings</div><a class="muted small" href="#findings">all →</a></div>
      <div class="card-body" role="region" aria-labelledby="overview-findings-heading" tabindex="0">${findingRows(S.findings.filter((f) => f.type !== "fail").slice(0, 7))}</div></div>
  </div>`;
}

function drawChart(frame) {
  const width = frame.clientWidth;
  if (!width) return;
  const height = Number.parseInt(getComputedStyle(frame).getPropertyValue("--chart-height"), 10);
  const size = `${width}:${height}`;
  if (frame.dataset.size === size) return;
  frame.dataset.size = size;
  frame.querySelector(".chart-plot").innerHTML = S.events.length
    ? chartSVG(width, height)
    : '<div class="empty">No data yet</div>';
}

function chartSVG(width, height) {
  const left = 34, right = width - 16, top = 15, bottom = height - 27;
  const start = Date.parse(S.events[0].t);
  const end = Math.max(S.now.getTime(), Date.parse(S.events.at(-1).t), start + 60000);
  const points = S.passSeries.map((t, index) => [Date.parse(t), index + 1]);
  const maximum = Math.max(4, Math.ceil(points.length / 2) * 2);
  const x = (t) => left + ((t - start) / (end - start)) * (right - left);
  const y = (count) => bottom - (count / maximum) * (bottom - top);
  let line = `M${left},${bottom}`;
  let previous = 0;
  for (const [time, count] of points) {
    line += `H${x(time)}V${y(count)}`;
    previous = count;
  }
  line += `H${right}`;
  const area = `${line}V${bottom}Z`;
  const grid = [0, maximum / 2, maximum].map((value) => {
    const row = y(value);
    return `<line class="chart-grid" x1="${left}" x2="${right}" y1="${row}" y2="${row}"/><text x="${left - 8}" y="${row + 4}" text-anchor="end">${value}</text>`;
  }).join("");
  const tickCount = width < 400 ? 3 : 5;
  const ticks = Array.from({ length: tickCount }, (_, index) => {
    const time = start + index / (tickCount - 1) * (end - start);
    const anchor = index === 0 ? "start" : index === tickCount - 1 ? "end" : "middle";
    return `<text x="${x(time)}" y="${height - 6}" text-anchor="${anchor}">${fmtTime(time)}</text>`;
  }).join("");
  const promotions = S.promotions.map((promotion, index) => {
    const time = Date.parse(promotion.t);
    const px = x(time);
    const py = y(points.filter(([passTime]) => passTime <= time).length);
    const labelY = 31 + (index % 3) * 17;
    const placeLeft = px > width / 2;
    const labelX = px + (placeLeft ? -8 : 8);
    const labelWidth = placeLeft ? labelX - left : right - labelX;
    const caption = esc(promotion.caption);
    return `<g><title>${caption}</title><line class="chart-promo-line" x1="${px}" x2="${px}" y1="${labelY}" y2="${py}"/><circle class="chart-promo-dot" cx="${px}" cy="${py}" r="4.5"/><foreignObject x="${placeLeft ? left : labelX}" y="${labelY - 14}" width="${labelWidth}" height="17"><div class="chart-promo-label ${placeLeft ? "align-end" : ""}">${caption}</div></foreignObject></g>`;
  }).join("");
  return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Cumulative verifier passes over time">${grid}<path class="chart-area" d="${area}"/><path class="chart-line" d="${line}"/>${promotions}${ticks}</svg>`;
}

const KIND_TEXT = {
  agent_spawned: (e) => [`Spawned ${e.agent_id}`, `${(e.payload?.mode || "seed")}${e.payload?.parents?.length ? " of " + e.payload.parents.join(" × ") : ""} · skills: ${(e.payload?.skills || []).join(", ")}${e.payload?.reason ? " · " + e.payload.reason : ""}`],
  idea: (e) => [`Idea: ${e.payload?.title || ""}`, e.payload?.text],
  experiment_started: (e) => [`Experiment ${e.payload?.exp_id || ""} started`, `${e.gpu_type || "CPU"} · ${(e.payload?.tiles || []).length} tile(s)`],
  experiment_finished: (e) => [`Experiment ${e.payload?.exp_id || ""} ${e.payload?.status || "finished"}`, `${e.gpu_type || "CPU"} · ${fmtMoney(e.cost_usd)}${e.payload?.note ? " · " + e.payload.note : ""}`],
  candidate_submitted: (e) => [`Submitted ${e.payload?.exp_id || ""} for judging`, ""],
  verdict: (e) => [e.payload?.pass ? "Verifier: pass" : "Verifier: fail", `${e.payload?.exp_id || ""}${e.payload?.beats_champion ? " · beats the current best" : ""}${e.payload?.reason ? " · " + e.payload.reason : ""}`],
  promoted: (e) => [`New best: ${e.agent_id}`, e.payload?.caption || ""],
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
const FINDING_BADGE = { promoted: ["b-champion", "new best"], pass: ["b-pass", "pass"], finding: ["b-violet", "finding"], fail: ["b-fail", "fail"] };
function findingRows(rows) {
  if (!rows.length) return `<div class="empty">no findings yet</div>`;
  return rows.map((f) => { const [cls, lbl] = FINDING_BADGE[f.type];
    return `<div class="finding-row" data-agent="${esc(f.agent)}"><span class="badge ${cls}"><span class="dot"></span>${lbl}</span><div><div class="title">${esc(f.title)} <span class="muted" style="font-weight:400">· ${esc(f.agent)}</span></div><div class="sub">${esc(f.text)}</div></div><span class="when muted small" data-relative="${esc(f.t)}">${ago(f.t, S.now)}</span></div>`; }).join("");
}

function statusBadge(a) {
  if (a.id === S.champion) return `<span class="badge b-champion"><span class="dot"></span>best</span>`;
  return `<span class="badge b-${a.status}"><span class="dot"></span>${a.status}</span>`;
}
function pageMain() {
  const ags = [...S.agents.values()].sort((a, b) => (a.status === "running" ? -1 : 1) - (b.status === "running" ? -1 : 1) || a.id.localeCompare(b.id));
  const item = (id, name, right, active) => `<div class="sl-item ${active ? "active" : ""}" data-session="${esc(id)}">${right}<span class="name">${name}</span></div>`;
  const list = `
    <div class="sl-group">${icon("main")} Main agent</div>
    ${item("__main", "Orchestrator · population control", `<span class="badge b-violet">GA</span>`, selectedSession === "__main")}
    <div class="sl-group">${icon("agent")} Research agents <span class="faint">(${ags.length})</span></div>
    ${ags.map((a) => item(a.id, `${esc(a.idea?.title || "thinking…")}`, `${a.status === "running" ? `<span class="dot live ${a.activeGpu ? "pulse" : ""}"></span>` : a.status === "killed" ? `<span style="color:var(--red)">${icon("x")}</span>` : `<span style="color:var(--green)">${icon("check")}</span>`}<span class="id">${esc(a.id)}</span>`, selectedSession === a.id)).join("")}`;
  let head, body;
  if (selectedSession === "__main") {
    head = `<div><div style="font-weight:600">Main agent · orchestrator</div><div class="muted small">spawns, crossovers, skill mutations, GPU grants, nudges, kills, promotions</div></div><span class="pill">${S.main.length} decisions</span>`;
    body = S.main.slice().reverse().map(mainMsg).join("") || `<div class="empty">no decisions yet</div>`;
  } else {
    const a = S.agents.get(selectedSession);
    head = a ? `<div><div style="font-weight:600;display:flex;gap:8px;align-items:center">${esc(a.id)} ${statusBadge(a)} ${a.mode !== "seed" ? `<span class="badge b-neutral">${a.mode} of ${a.parents.join(" × ")}</span>` : ""}</div><div class="muted small">${esc(a.idea?.title || "")}</div></div><span class="pill">${fmtMoney(a.spent)} / $30</span>` : "";
    body = a ? `<div class="rpc-tail-head">live transcript <span class="faint">· session/rpc.jsonl</span></div><div id="rpc-tail" class="rpc-tail"><div class="faint">loading…</div></div>` + a.events.slice().reverse().map(mainMsg).join("") : "";
  }
  return `<div class="page-head"><div><h1>Main agent</h1><p>The orchestrator steering the population, and every research agent's session</p></div></div>
    <div class="sessions"><div class="card session-list">${list}</div><div class="card session-view"><div class="sv-head">${head}</div><div class="sv-body">${body}</div></div></div>`;
}
const MSG_STYLE = { agent_spawned: ["branch", "var(--violet)", "var(--violet-bg)"], skill_injected: ["spark", "var(--amber)", "var(--amber-bg)"], skill_created: ["spark", "var(--violet)", "var(--violet-bg)"], promoted: ["crown", "var(--amber)", "var(--amber-bg)"], agent_killed: ["x", "var(--red)", "var(--red-bg)"], verdict: ["check", "var(--green)", "var(--green-bg)"], experiment_started: ["gpu", "var(--blue)", "var(--blue-bg)"], experiment_finished: ["flask", "var(--blue)", "var(--blue-bg)"], idea: ["bulb", "var(--amber)", "var(--amber-bg)"], finding: ["findings", "var(--violet)", "var(--violet-bg)"], nudge: ["alert", "var(--amber)", "var(--amber-bg)"], gpu_decision: ["gpu", "var(--slate)", "var(--slate-bg)"], provider_switch: ["swap", "var(--slate)", "var(--slate-bg)"], operator_steer: ["alert", "var(--violet)", "var(--violet-bg)"] };
function mainMsg(e) {
  const tone = e.payload?.severity === "critical" ? "red" : "amber";
  const alertStyle = ["alert", `var(--${tone})`, `var(--${tone}-bg)`];
  const [ic, fg, bg] = e.kind === "attention" ? alertStyle : MSG_STYLE[e.kind] || ["activity", "var(--slate)", "var(--slate-bg)"];
  const [what, detail] = describe(e);
  const gpu = e.gpu_type ? gpuChip(e.gpu_type, e.gpu_count) : "";
  return `<div class="msg"><div class="ico" style="color:${fg};background:${bg}">${icon(ic)}</div><div><div class="bubble"><div class="h">${esc(what)} ${gpu}</div>${detail ? `<div class="b">${esc(detail)}</div>` : ""}</div><div class="t">${fmtTime(e.t)} · <span data-relative="${esc(e.t)}">${ago(e.t, S.now)}</span></div></div></div>`;
}

function pageFindings() {
  const types = ["all", "promoted", "pass", "finding", "fail"];
  const counts = Object.fromEntries(types.map((t) => [t, t === "all" ? S.findings.length : S.findings.filter((f) => f.type === t).length]));
  const rows = S.findings.filter((f) => findingFilter === "all" || f.type === findingFilter);
  const label = { all: "All", promoted: "New bests", pass: "Passes", finding: "Findings", fail: "Rejected" };
  return `<div class="page-head"><div><h1>Findings & efforts</h1><p>What the population has learned, and every verdict</p></div></div>
  <div class="grid-stats">
    ${statCard("crown", "New bests", counts.promoted, "times the lead changed")}
    ${statCard("check", "Passed", counts.pass, "verifier passes")}
    ${statCard("x", "Rejected", counts.fail, "verifier fails")}
    ${statCard("bulb", "Findings", counts.finding, "reported by agents")}
    ${statCard("flask", "Experiments", S.experiments, fmtMoney(S.spent) + " spent")}
  </div>
  <div class="filter-tags">${types.map((t) => `<span class="tag ${findingFilter === t ? "on" : ""}" data-filter="${t}">${label[t]}<b>${counts[t]}</b></span>`).join("")}</div>
  <div class="card"><table class="t"><thead><tr><th style="width:110px">Type</th><th>Summary</th><th style="width:120px">Agent</th><th style="width:220px">Idea</th><th style="width:110px">When</th></tr></thead><tbody>
  ${rows.map((f) => { const [cls, lbl] = FINDING_BADGE[f.type]; const a = S.agents.get(f.agent);
    return `<tr class="click" data-agent="${esc(f.agent)}"><td><span class="badge ${cls}"><span class="dot"></span>${lbl}</span></td><td><div style="font-weight:600">${esc(f.title)}</div><div class="muted small">${esc(f.text)}</div></td><td class="mono small">${esc(f.agent)}</td><td class="small">${esc(a?.idea?.title || "")}</td><td class="muted small">${fmtTime(f.t)}</td></tr>`; }).join("") || `<tr><td colspan="5" class="empty">nothing yet</td></tr>`}
  </tbody></table></div>`;
}

// ---------- lineage graph ----------
const ZOOM_RANGE = [0.2, 2];
const WHEEL_ZOOM_STEP = Math.log2(1.12);
const WHEEL_GESTURE_GAP_MS = 150;
const NODE_W = 292, NODE_H = 186, COL_GAP = 130, ROW_GAP = 30;
function pageLineageShell() {
  return `<div class="page-head"><div><h1>Lineage</h1><p>Every research agent, what it is testing, the GPUs it used, and who it descends from</p></div><span class="pill">${icon("graph")} drag or swipe to pan · pinch or wheel to zoom</span></div>
  <div class="graph-shell" id="gshell">
    <div class="legend">
      <div class="row"><span><span class="badge b-running"><span class="dot"></span>running</span></span><span><span class="badge b-champion"><span class="dot"></span>best</span></span><span><span class="badge b-finished"><span class="dot"></span>finished</span></span><span><span class="badge b-killed"><span class="dot"></span>killed</span></span></div>
      <div class="row"><span><i class="ln" style="border-color:var(--edge-child)"></i>child</span><span><i class="ln" style="border-color:var(--edge-crossover);border-top-style:dashed"></i>crossover</span><span><i class="ln" style="border-color:var(--edge-best)"></i>path to best</span><span>${gpuChip("L4")}${gpuChip("L40S")}${gpuChip("A100")}${gpuChip("H100")}</span></div>
    </div>
    <div class="zoom">
      <button type="button" data-z="1.2" aria-label="Zoom in">+</button>
      <button type="button" data-z="${1 / 1.2}" aria-label="Zoom out">−</button>
      <button type="button" data-z="fit" aria-label="Fit all nodes">⤢</button>
    </div>
    <div class="graph-canvas" id="gcanvas"><div class="graph-edges"></div><div class="graph-nodes"></div></div>
  </div>`;
}
function layout(heights) {
  const ags = [...S.agents.values()];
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
function championPath() {
  const path = new Set(); let cur = S.champion;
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
  const nodes = d3Graph.select(canvas.querySelector(".graph-nodes"))
    .selectAll(".node")
    .data([...S.agents.values()], (agent) => agent.id)
    .join((enter) => enter.append("div").attr("data-agent", (agent) => agent.id));

  nodes.each(function (agent) {
    const status = agent.id === S.champion ? "champion" : agent.status;
    const entering = !seenNodes.has(agent.id) || this.classList.contains("enter");
    this.className = `node ${status}${entering ? " enter" : ""}`;
    seenNodes.add(agent.id);
    const contents = nodeContents(agent);
    if (contents === this.graphContents) return;
    this.innerHTML = contents;
    this.graphContents = contents;
  });

  const heights = new Map(nodes.nodes().map((node) => [node.dataset.agent, node.offsetHeight]));
  const { pos, gens } = layout(heights);
  nodes.each(function (agent) {
    const { x, y } = pos.get(agent.id);
    this.style.left = `${x}px`;
    this.style.top = `${y}px`;
  });
  const cpath = championPath();
  let edges = "";
  for (const a of S.agents.values()) {
    const to = pos.get(a.id); if (!to) continue;
    for (const pid of a.parents) {
      const from = pos.get(pid); if (!from) continue;
      const x1 = from.x + NODE_W, y1 = from.y + heights.get(pid) / 2;
      const x2 = to.x, y2 = to.y + heights.get(a.id) / 2, mx = (x1 + x2) / 2;
      const onPath = cpath.has(a.id) && cpath.has(pid);
      const cross = a.parents.length > 1;
      const stroke = onPath ? "var(--edge-best)" : cross ? "var(--edge-crossover)" : "var(--edge-child)";
      edges += `<path d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2 - 6},${y2}" fill="none" stroke="${stroke}" stroke-width="${onPath ? 3 : 1.8}" ${cross && !onPath ? 'stroke-dasharray="6 5"' : ""} marker-end="url(#arr-${onPath ? "a" : cross ? "v" : "g"})" opacity="${onPath ? 1 : 0.85}"/>`;
      if (pid === a.parents[0]) edges += `<text x="${mx}" y="${(y1 + y2) / 2 - 6}" text-anchor="middle" style="font-size:11px;fill:${stroke};font-family:var(--sans);font-weight:600">${cross ? "crossover" : "child"}</text>`;
    }
  }
  const marker = (id, c) => `<marker id="arr-${id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="${c}"/></marker>`;
  const labels = gens.map((g) => `<div class="gen-label" style="left:${g * (NODE_W + COL_GAP)}px;top:-34px">${g === 0 ? "Generation 0 · seeds" : "Generation " + g}</div>`).join("");
  canvas.querySelector(".graph-edges").innerHTML = `<svg class="edges" width="10" height="10"><defs>${marker("g", "var(--edge-child)")}${marker("v", "var(--edge-crossover)")}${marker("a", "var(--edge-best)")}</defs>${edges}</svg>${labels}`;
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

// ---------- drawer (agent detail) ----------
function openDrawer(id) {
  const a = S.agents.get(id); if (!a) return;
  const d = document.getElementById("drawer");
  const verdicts = a.verdicts.slice().reverse().map((v) => `<div class="feed-item" style="grid-template-columns:80px 1fr auto"><span class="badge ${v.pass ? "b-pass" : "b-fail"}"><span class="dot"></span>${v.pass ? "pass" : "fail"}</span><div class="small">${esc(v.exp_id || "")}${v.beats_champion ? " · beat the best" : ""}</div><span class="when">${fmtTime(v.t)}</span></div>`).join("") || `<div class="faint">no verdicts yet</div>`;
  const exps = a.experiments.slice().reverse().map((x) => `<div class="feed-item" style="grid-template-columns:90px 1fr auto">${gpuChip(x.gpu)}<div class="small">${esc(x.exp || "")} · ${esc(x.status || "")}</div><span class="when">${fmtMoney(x.cost)}</span></div>`).join("") || `<div class="faint">no experiments yet</div>`;
  d.innerHTML = `<div class="dh"><div class="node-ico ${a.id === S.champion ? "champion" : esc(a.status)}">${icon(a.id === S.champion ? "crown" : "agent")}</div><div class="drawer-agent"><div style="font-weight:600">${esc(a.id)} ${statusBadge(a)}</div><div class="muted small">${esc(a.mode)}${a.parents.length ? " of " + esc(a.parents.join(" × ")) : ""} · island ${a.island}${a.provider ? " · " + esc(a.provider) : ""}</div></div><button onclick="document.getElementById('drawer').classList.remove('open')">close</button></div>
    <div class="sec"><h4>Core idea</h4><div style="font-weight:600">${esc(a.idea?.title || "—")}</div><div class="muted" style="margin-top:4px">${esc(a.idea?.text || "")}</div></div>
    <div class="sec"><h4>Skills (mutations)</h4><div class="node-chips">${a.skills.map((s) => `<span class="chip">${icon("spark")}${esc(s)}</span>`).join("") || "—"}</div></div>
    <div class="sec"><h4>Scoreboard</h4><div class="stat-sub" style="font-size:13px"><span>${a.passes} passes</span><span>${a.wins} matchups won</span><span>${a.experiments.length} experiments</span><span>${fmtMoney(a.spent)} of $30</span></div></div>
    ${a.findings.length ? `<div class="sec"><h4>Findings</h4>${a.findings.map((f) => `<div style="margin-bottom:6px">• ${esc(f.text)}</div>`).join("")}</div>` : ""}
    ${a.thumbs?.length ? `<div class="sec"><h4>Verifier renders</h4><div class="thumbs">${a.thumbs.map((t) => `<img src="${esc(t)}" alt="">`).join("")}</div></div>` : ""}
    ${a.method ? `<div class="sec"><h4>method.md</h4><pre>${esc(a.method)}</pre></div>` : ""}
    <div class="sec"><h4>Verdicts</h4>${verdicts}</div>
    <div class="sec"><h4>Experiments</h4>${exps}</div>`;
  d.classList.add("open");
}

function bind() {
  document.querySelectorAll("[data-session]").forEach((el) => (el.onclick = () => { selectedSession = el.dataset.session; render(); }));
  document.querySelectorAll("[data-filter]").forEach((el) => (el.onclick = () => { findingFilter = el.dataset.filter; render(); }));
  document.querySelectorAll("[data-agent]").forEach((el) => { if (!el.classList.contains("node")) el.onclick = () => openDrawer(el.dataset.agent); });
  if (selectedSession && selectedSession !== "__main") void refreshTranscript(selectedSession);
}

// ---------- live transcript (session/rpc.jsonl via hub run-file endpoint) ----------
const tailState = { key: "", at: 0 };

function rpcLine(r) {
  const cut = (s, n) => { s = String(s ?? "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
  if (r.dir === "cmd") {
    const msg = r.message ? `: ${cut(r.message, 160)}` : "";
    return `<div class="tl cmd"><span class="tg">orchestrator →</span>${esc(r.cmd || "")}${esc(msg)}</div>`;
  }
  if (r.driver) {
    const label = { ready: `session ready ${r.session_id || ""}`, error: `driver error: ${cut(r.message)}`,
      provider_switch: `provider ${r.from || "?"} → ${r.to || "?"}`, pong: null, heartbeat: null }[r.driver];
    return label ? `<div class="tl sys">${esc(label)}</div>` : null;
  }
  const t = r.type;
  if (t === "message_end" && r.message) {
    const text = (r.message.content || []).map((b) => b.text || "").join("");
    if (!text.trim()) return null;
    return `<div class="tl ${r.message.role === "assistant" ? "asst" : "usr"}"><span class="tg">${esc(r.message.role || "?")}</span>${esc(cut(text, 380))}</div>`;
  }
  if (t === "tool_call") {
    const args = r.input ?? r.args ?? r.arguments ?? r.tool_input ?? "";
    return `<div class="tl tool"><span class="tg">tool call</span>${esc(r.name || r.tool || r.tool_name || "?")} ${esc(cut(typeof args === "string" ? args : JSON.stringify(args), 180))}</div>`;
  }
  if (t === "tool_result") {
    const s = typeof (r.result ?? r.output) === "string" ? (r.result ?? r.output) : JSON.stringify(r.result ?? r.output ?? "");
    return `<div class="tl res"><span class="tg">result</span>${esc(cut(s, 220))}</div>`;
  }
  if (t === "agent_start") return `<div class="tl turn">── turn started ──</div>`;
  if (t === "agent_settled") return `<div class="tl turn">── turn settled ──</div>`;
  if (t === "response" && r.success === false) return `<div class="tl sys">${esc(cut(r.error || "command failed"))}</div>`;
  return null;
}

async function refreshTranscript(agentId) {
  if (tailState.key === agentId && Date.now() - tailState.at < 6000) return;
  tailState.key = agentId;
  tailState.at = Date.now();
  let html = null;
  try {
    const res = await fetch(`/api/runs/${encodeURIComponent(agentId)}/session/file?path=rpc.jsonl`, { cache: "no-store", signal: AbortSignal.timeout(8000) });
    if (res.ok) {
      const text = await res.text();
      const items = [];
      for (const line of text.trim().split("\n").slice(-400)) {
        let r;
        try { r = JSON.parse(line); } catch { continue; }
        const item = rpcLine(r);
        if (item) items.push(item);
      }
      html = items.slice(-40).join("");
    }
  } catch {}
  const el = document.getElementById("rpc-tail");
  if (!el || tailState.key !== agentId) return;
  el.innerHTML = html || `<div class="faint">no transcript yet</div>`;
  el.scrollTop = el.scrollHeight;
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
else void pollLive();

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


// Real spend from Modal billing (all apps + model endpoints), polled every 2 min; falls back to the gateway's GPU estimate.
let BILLING = null, billingAt = 0;
async function refreshBilling(since) {
  if (!since || Date.now() - billingAt < 120000) return;
  billingAt = Date.now();
  const r = await fetch(`api/billing?since=${encodeURIComponent(since)}`).catch(() => null);
  if (!r || !r.ok) return;
  BILLING = await r.json();
  render();
}
function spentCard(S) {
  refreshBilling(S.events[0]?.t);
  if (!BILLING) return statCard("dollar", "Spent", fmtMoney(S.spent), "GPU estimate · loading Modal billing…");
  const items = Object.entries(BILLING.by_item).filter(([, v]) => v >= 0.01);
  const tip = items.map(([k, v]) => `${k}: ${fmtMoney(v)}`).join("\n");
  const top = items.slice(0, 2).map(([k, v]) => `${k.replace(/^(ep-)?zerosearch-/, "")} ${fmtMoney(v)}`).join(" · ");
  return `<div title="${esc(tip)}">${statCard("dollar", "Spent (Modal billing)", fmtMoney(BILLING.total_usd), `${esc(top)} · GPU est. ${fmtMoney(S.spent)}`)}</div>`;
}
