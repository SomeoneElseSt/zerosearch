/* zerosearch live view v3
 * Hero: living lineage graph of the agent population.
 * Below: plain-language lead curve, counters, and a click-through detail panel.
 * Modes: live (polls the hub through the frontend's /api proxy), ?demo (replay
 * fixture.json at ?speed=N), ?fixture (fixture shown in full).
 */
"use strict";

const qs = new URLSearchParams(location.search);
const DEMO = qs.has("demo");
const FIXTURE_MODE = qs.has("fixture");
const SPEED = Math.max(1, parseFloat(qs.get("speed") || "30"));
const LOOP = qs.get("loop") !== "0";
const POLL_MS = 2500;
const MAX_GPUS = 8;
const SVG_NS = "http://www.w3.org/2000/svg";

const SKILL_COLORS = ["#b79bff", "#6cc7ff", "#f5b942", "#46d39a", "#ff8fb1", "#ffb08a"];
const GPU_COLORS = { "L4": "#6cc7ff", "L40S": "#b79bff", "A100-80GB": "#f5b942", "H100": "#ff8fb1", "cpu": "#8b909a" };

const state = {
  events: [],
  fixture: null,
  agentsMeta: null,
  leaderboard: null,
  mode: "live",          // live | demo | fixture
  lastT: null,
  model: null,
  selected: null,
  thumbCache: new Map(),
  graph: { nodes: new Map(), edges: new Map(), genLabels: new Map() },
};

const demo = { evs: [], idx: 0, clock: 0, last: 0, doneAt: 0, active: false };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const ts = (e) => Date.parse(e.t);
const fmtTime = (iso) => new Date(iso).toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit" });
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/* ------------------------------------------------------------------ data */

async function fetchJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${url} -> ${r.status}`);
  return r.json();
}

function normalizeEvents(data) {
  const list = Array.isArray(data) ? data : (data && data.events) || [];
  return list.filter((e) => e && e.t && e.kind);
}

function mergeEvents(fresh) {
  const seen = new Set(state.events.map((e) => e.t + e.agent_id + e.kind + (e.payload && e.payload.exp_id ? e.payload.exp_id : "")));
  for (const e of fresh) {
    const k = e.t + e.agent_id + e.kind + (e.payload && e.payload.exp_id ? e.payload.exp_id : "");
    if (!seen.has(k)) { state.events.push(e); seen.add(k); }
  }
  state.events.sort((a, b) => a.t.localeCompare(b.t));
}

async function loadFixture() {
  if (!state.fixture) state.fixture = await fetchJSON("fixture.json");
  return state.fixture;
}

async function poll() {
  try {
    const since = state.lastT ? `?since=${encodeURIComponent(state.lastT)}&limit=2000` : "?limit=2000";
    const [evData, agents, board] = await Promise.all([
      fetchJSON("/api/events" + since),
      fetchJSON("/api/agents").catch(() => null),
      fetchJSON("/api/leaderboard").catch(() => null),
    ]);
    const fresh = normalizeEvents(evData);
    fresh.sort((a, b) => a.t.localeCompare(b.t));
    if (fresh.length) {
      mergeEvents(fresh);
      state.lastT = fresh[fresh.length - 1].t;
    }
    if (agents) state.agentsMeta = Array.isArray(agents) ? agents : agents.agents;
    if (board) state.leaderboard = Array.isArray(board) ? board : board.candidates || board.leaderboard;
    state.mode = "live";
    setPill("live", "live");
    render();
  } catch {
    if (state.mode === "live") {
      const fx = await loadFixture().catch(() => null);
      if (fx) {
        state.mode = "fixture";
        state.events = normalizeEvents(fx).sort((a, b) => a.t.localeCompare(b.t));
        state.leaderboard = fx.leaderboard || null;
        setPill("fixture", "fixture");
      } else {
        setPill("offline", "offline");
      }
    }
    render();
  }
}

/* --------------------------------------------------------- demo replay */

function clearGraph() {
  const g = state.graph;
  for (const rec of g.nodes.values()) rec.g.remove();
  for (const el of g.edges.values()) el.remove();
  for (const el of g.genLabels.values()) el.remove();
  g.nodes.clear(); g.edges.clear(); g.genLabels.clear();
}

function demoReset() {
  demo.evs = normalizeEvents(state.fixture).slice().sort((a, b) => a.t.localeCompare(b.t));
  demo.idx = 0;
  demo.clock = demo.evs.length ? ts(demo.evs[0]) : 0;
  demo.last = 0;
  demo.doneAt = 0;
  demo.active = true;
  state.events = [];
  clearGraph();
  render();
}

function demoFrame(now) {
  if (!demo.active) return;
  const dt = demo.last ? Math.min(250, now - demo.last) : 0;
  demo.last = now;
  demo.clock += dt * SPEED;
  let added = 0;
  while (demo.idx < demo.evs.length && ts(demo.evs[demo.idx]) <= demo.clock) {
    state.events.push(demo.evs[demo.idx++]);
    added++;
  }
  if (added) render();
  updateReplayBar();
  updateClock();
  if (demo.idx >= demo.evs.length) {
    if (!demo.doneAt) demo.doneAt = now;
    if (LOOP && now - demo.doneAt > 7000) { demoReset(); requestAnimationFrame(demoFrame); return; }
  }
  requestAnimationFrame(demoFrame);
}

function updateReplayBar() {
  const bar = $("replay-bar");
  if (!bar) return;
  bar.hidden = state.mode !== "demo";
  if (state.mode === "demo" && demo.evs.length) {
    bar.firstElementChild.style.width = `${(demo.idx / demo.evs.length) * 100}%`;
  }
}

/* -------------------------------------------------------------- model */

function newAgent(id) {
  return {
    id, parents: [], children: [], skills: [], status: "running", idea: null, ideas: 0,
    verdicts: [], passes: 0, fails: 0, bestRating: 0, exps: 0, spend: 0, spawnT: null,
    killed: false, finished: false, runningExps: new Set(), promotions: 0,
    lastVerdict: null, island: null, champion: false,
  };
}

function buildModel() {
  const agents = new Map();
  const get = (id) => {
    if (!id) return null;
    let a = agents.get(id);
    if (!a) { a = newAgent(id); agents.set(id, a); }
    return a;
  };
  const expAgent = new Map();
  const running = new Map();
  const promotions = [];
  const ladder = [];
  let championExp = null, championAgent = null, wins = 0;
  let spend = 0, exps = 0, passes = 0, fails = 0, verdictCount = 0;

  for (const e of state.events) {
    const p = e.payload || {};
    const t = ts(e);
    const a = get(e.agent_id);

    if (e.kind === "agent_spawned") {
      const parents = (Array.isArray(p.parents) && p.parents.length ? p.parents : [e.parent_id]).filter(Boolean);
      a.parents = parents;
      a.spawnT = t;
      a.island = p.island ?? a.island;
      a.skills = Array.isArray(p.skills) ? p.skills.slice() : a.skills;
      a.status = "running";
      for (const pid of parents) get(pid).children.push(a.id);
    } else if (e.kind === "idea") {
      a.ideas++;
      a.idea = { title: p.title || (p.text ? String(p.text).split(/[.\n]/)[0] : a.id), text: p.text || "" };
    } else if (e.kind === "experiment_started") {
      if (p.exp_id) {
        running.set(p.exp_id, { agent: a.id, gpu: e.gpu_type || "GPU", t });
        expAgent.set(p.exp_id, a.id);
        a.runningExps.add(p.exp_id);
        a.runningGpu = e.gpu_type || a.runningGpu;
      }
    } else if (e.kind === "experiment_finished") {
      if (p.exp_id) { running.delete(p.exp_id); a.runningExps.delete(p.exp_id); }
      if (!a.runningExps.size) a.runningGpu = null;
      a.exps++; exps++;
      a.spend += e.cost_usd || 0; spend += e.cost_usd || 0;
    } else if (e.kind === "verdict") {
      verdictCount++;
      const v = { t, exp: p.exp_id || "?", pass: !!p.pass, beats: !!p.beats_champion, rating: p.rating ?? null };
      a.verdicts.push(v);
      a.lastVerdict = v;
      if (v.pass) { a.passes++; passes++; } else { a.fails++; fails++; }
      if (v.rating) a.bestRating = Math.max(a.bestRating, v.rating);
      if (p.exp_id) expAgent.set(p.exp_id, a.id);
      if (!championExp && v.pass) {
        championExp = v.exp; championAgent = a.id; wins = 1;
        ladder.push({ t, wins, exp: v.exp, agent: a.id, kind: "first" });
      } else if (v.beats) {
        championExp = v.exp; championAgent = a.id; wins += 1;
        ladder.push({ t, wins, exp: v.exp, agent: a.id, kind: "promotion" });
      } else if (v.pass && championExp) {
        wins += 1;
        ladder.push({ t, wins, exp: championExp, agent: championAgent, kind: "defense" });
      }
    } else if (e.kind === "promoted") {
      a.promotions++;
      promotions.push({ t, agent: a.id, exp: p.exp_id, level: p.level || "", caption: p.caption || "", rating: p.rating });
    } else if (e.kind === "skill_injected") {
      if (p.skill && !a.skills.includes(p.skill)) a.skills.push(p.skill);
    } else if (e.kind === "agent_killed") {
      a.killed = true; a.status = "killed";
    } else if (e.kind === "agent_finished") {
      a.finished = true; a.status = "finished";
    } else if (e.kind === "budget_exceeded" && p.spent) {
      a.spend = Math.max(a.spend, p.spent);
    }
  }

  // hub /agents is authoritative when present
  if (state.agentsMeta) {
    for (const m of state.agentsMeta) {
      const a = get(m.agent_id);
      if (!a) continue;
      const st = String(m.status || "").toLowerCase();
      if (!a.killed && !a.finished) {
        if (st === "killed" || st === "dead") { a.killed = true; a.status = "killed"; }
        else if (st === "finished" || st === "done") { a.finished = true; a.status = "finished"; }
      }
      if (Array.isArray(m.skills)) for (const s of m.skills) if (!a.skills.includes(s)) a.skills.push(s);
      if (typeof m.spent === "number") a.spend = Math.max(a.spend, m.spent);
      if (m.parent_id && !a.parents.length) a.parents = [m.parent_id];
    }
  }

  for (const a of agents.values()) {
    if (a.killed) a.status = "killed";
    else if (a.finished) a.status = "finished";
    else if (a.lastVerdict && !a.lastVerdict.pass) a.status = "failed";
    else if (a.passes) a.status = "passed";
    else a.status = "running";
  }
  if (championAgent && agents.has(championAgent)) agents.get(championAgent).champion = true;

  const runningAgents = [...agents.values()].filter((a) => !a.killed && !a.finished).length;
  const champion = championAgent ? agents.get(championAgent) : null;

  // big populations: dead-end branches collapse to keep the tree readable
  const hidden = new Set();
  if (agents.size > 30) {
    for (const a of agents.values()) {
      if ((a.status === "killed" || a.status === "finished") && !a.children.length) hidden.add(a.id);
    }
  }

  return {
    agents, hidden, championExp, championAgent, champion, ladder, promotions,
    counters: { agents: runningAgents, gpus: running.size, spend, exps, passes, fails, verdicts: verdictCount, wins },
  };
}

/* ------------------------------------------------------------- layout */

function resolveColumn(list, y, minY, maxY, gap) {
  const sorted = list.slice().sort((a, b) => y.get(a) - y.get(b));
  for (let i = 0; i < sorted.length; i++) {
    const id = sorted[i];
    let v = clamp(y.get(id), minY, maxY);
    if (i > 0) v = Math.max(v, y.get(sorted[i - 1]) + gap);
    y.set(id, v);
  }
  const last = sorted[sorted.length - 1];
  const over = y.get(last) - maxY;
  if (over > 0) for (const id of sorted) y.set(id, y.get(id) - over);
  const first = sorted[0];
  const under = minY - y.get(first);
  if (under > 0) for (const id of sorted) y.set(id, y.get(id) + under);
}

function computeLayout(model, W, H) {
  const agents = model.agents;
  const ids = [...agents.keys()].filter((id) => !(model.hidden && model.hidden.has(id)));
  if (!ids.length) return { pos: new Map(), gen: new Map(), maxGen: 0, padL: 0, padT: 0 };

  const padL = 64, padR = 150, padT = 56, padB = 64;
  const gen = new Map(ids.map((id) => [id, 0]));
  for (let it = 0; it < ids.length; it++) {
    let changed = false;
    for (const id of ids) {
      const a = agents.get(id);
      let g = 0;
      for (const p of a.parents) if (agents.has(p)) g = Math.max(g, gen.get(p) + 1);
      if (g !== gen.get(id)) { gen.set(id, g); changed = true; }
    }
    if (!changed) break;
  }
  const maxGen = Math.max(0, ...gen.values());
  const cols = new Map();
  for (const id of ids) {
    const g = gen.get(id);
    if (!cols.has(g)) cols.set(g, []);
    cols.get(g).push(id);
  }
  for (const list of cols.values()) list.sort((a, b) => (agents.get(a).spawnT ?? 0) - (agents.get(b).spawnT ?? 0));

  const span = H - padT - padB;
  const avail = W - padL - padR;
  // centre against at least two generations so the tree does not jump when gen 1 appears
  const effGen = Math.max(maxGen, 2);
  const colW = clamp(avail / effGen, 300, 470);
  const startX = padL + Math.max(0, (avail - effGen * colW) / 2);
  const xOf = (g) => startX + g * colW;
  const y = new Map();
  for (const [g, list] of cols) {
    const n = list.length;
    list.forEach((id, i) => y.set(id, n === 1 ? padT + span / 2 : padT + (span * i) / (n - 1)));
  }
  for (let it = 0; it < 6; it++) {
    for (let g = 1; g <= maxGen; g++) {
      const list = cols.get(g) || [];
      for (const id of list) {
        const a = agents.get(id);
        const ps = a.parents.filter((p) => agents.has(p));
        if (ps.length) y.set(id, ps.reduce((s, p) => s + y.get(p), 0) / ps.length);
      }
      const gap = list.length > 1 ? Math.min(110, span / (list.length - 1)) : 0;
      if (gap) resolveColumn(list, y, padT, padT + span, gap);
    }
  }

  const ratings = [...agents.values()].map((a) => a.bestRating).filter((r) => r > 0);
  const rMin = ratings.length ? Math.min(...ratings) : 0;
  const rMax = ratings.length ? Math.max(...ratings) : 0;

  const pos = new Map();
  for (const id of ids) {
    const a = agents.get(id);
    const list = cols.get(gen.get(id)) || [];
    const gap = list.length > 1 ? Math.min(110, span / (list.length - 1)) : 130;
    const base = clamp(gap * 0.3, 8, 19);
    const q = rMax > rMin && a.bestRating ? (a.bestRating - rMin) / (rMax - rMin) : 0.35;
    const r = base * (0.82 + 0.42 * q);
    const x = xOf(gen.get(id));
    const roomRight = W - (x + r + 8) - 16;
    const roomLeft = x - r - 8 - 16;
    const side = roomRight >= 130 || roomRight >= roomLeft ? "right" : "left";
    const room = side === "right" ? roomRight : roomLeft;
    const titleChars = Math.floor(room / 6.2);
    const showTitle = list.length <= 5 && colW >= 330 && titleChars >= 12;
    pos.set(id, { x, y: y.get(id), r, gen: gen.get(id), showTitle, titleChars, side });
  }
  return { pos, gen, maxGen, padL, padT, cols };
}

/* -------------------------------------------------------------- graph */

function renderLegend() {
  const items = [
    ["running", "running"], ["passed", "passed"], ["failed", "failed"],
    ["killed", "killed"], ["champion", "champion"],
  ];
  const colors = { running: "var(--run)", passed: "var(--pass)", failed: "var(--fail)", killed: "var(--dead)", champion: "var(--champ)" };
  const hidden = state.model && state.model.hidden ? state.model.hidden.size : 0;
  $("legend").innerHTML = items.map(([cls, label]) => `<span><i style="background:${colors[cls]}"></i>${label}</span>`).join("")
    + `<span><i style="background:transparent;border-top:2px dashed var(--cross);border-radius:0;height:0"></i>crossover</span>`
    + (hidden ? `<span class="lg-more">+${hidden} dead ends collapsed</span>` : "");
}

function initGraph() {
  const svg = $("graph");
  const viewport = document.createElementNS(SVG_NS, "g");
  viewport.setAttribute("id", "viewport");
  svg.appendChild(viewport);
  state.graph.viewport = viewport;
  state.view = { x: 0, y: 0, k: 1 };
  for (const layer of ["edges", "nodes", "labels"]) {
    const g = document.createElementNS(SVG_NS, "g");
    g.setAttribute("id", `layer-${layer}`);
    viewport.appendChild(g);
  }
}

function createNode(id) {
  const g = document.createElementNS(SVG_NS, "g");
  g.setAttribute("class", "node");
  g.dataset.id = id;
  g.style.opacity = "0";
  const hit = document.createElementNS(SVG_NS, "circle");
  hit.setAttribute("class", "hit");
  const halo = document.createElementNS(SVG_NS, "circle");
  halo.setAttribute("class", "halo");
  const ring = document.createElementNS(SVG_NS, "circle");
  ring.setAttribute("class", "ring");
  ring.setAttribute("stroke-dasharray", "3 5");
  const dot = document.createElementNS(SVG_NS, "circle");
  dot.setAttribute("class", "dot");
  dot.setAttribute("r", "0");
  const cross = document.createElementNS(SVG_NS, "path");
  cross.setAttribute("class", "cross");
  cross.setAttribute("d", "M -4 -4 L 4 4 M 4 -4 L -4 4");
  const badges = document.createElementNS(SVG_NS, "g");
  badges.setAttribute("class", "badges");
  const label = document.createElementNS(SVG_NS, "text");
  label.setAttribute("class", "label");
  label.setAttribute("dominant-baseline", "middle");
  label.textContent = id;
  const title = document.createElementNS(SVG_NS, "text");
  title.setAttribute("class", "title");
  g.append(hit, halo, ring, dot, cross, badges, label, title);
  requestAnimationFrame(() => { g.style.transition = "opacity .5s ease"; g.style.opacity = "1"; });
  return { g, hit, halo, ring, dot, cross, badges, label, title, sig: "" };
}

function skillColor(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return SKILL_COLORS[h % SKILL_COLORS.length];
}

function updateBadges(rec, a, r, side, y0) {
  const sig = a.skills.join(",") + "@" + y0 + side;
  if (rec.sig === sig) return;
  rec.sig = sig;
  rec.badges.textContent = "";
  const shown = a.skills.slice(0, 4);
  shown.forEach((s, i) => {
    const rect = document.createElementNS(SVG_NS, "rect");
    rect.setAttribute("class", "badge");
    rect.setAttribute("x", side === "left" ? -(r + 8) - (i + 1) * 8 : r + 8 + i * 8);
    rect.setAttribute("y", y0 - 4);
    rect.setAttribute("width", 5);
    rect.setAttribute("height", 5);
    rect.setAttribute("fill", skillColor(s));
    const title = document.createElementNS(SVG_NS, "title");
    title.textContent = s;
    rect.appendChild(title);
    rec.badges.appendChild(rect);
  });
  if (a.skills.length > 4) {
    const t = document.createElementNS(SVG_NS, "text");
    t.setAttribute("x", side === "left" ? -(r + 8) - 4 * 8 - 8 : r + 8 + 4 * 8 + 3);
    t.setAttribute("text-anchor", side === "left" ? "end" : "start");
    t.setAttribute("y", y0);
    t.setAttribute("fill", "#565b64");
    t.setAttribute("font-size", "8");
    t.setAttribute("font-family", "var(--mono)");
    t.textContent = `+${a.skills.length - 4}`;
    rec.badges.appendChild(t);
  }
}

function championPath(model) {
  const path = [];
  const seen = new Set();
  let id = model.championAgent;
  while (id && model.agents.has(id) && !seen.has(id)) {
    seen.add(id);
    path.push(id);
    const a = model.agents.get(id);
    const ps = a.parents.filter((p) => model.agents.has(p));
    if (!ps.length) break;
    ps.sort((p, q) => (model.agents.get(q).bestRating || 0) - (model.agents.get(p).bestRating || 0));
    id = ps[0];
  }
  return path.reverse();
}

function renderGraph(model) {
  const wrap = $("graph-wrap");
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (W < 40 || H < 40) return;
  const svg = $("graph");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const edgesLayer = $("layer-edges"), nodesLayer = $("layer-nodes"), labelsLayer = $("layer-labels");
  const { pos, maxGen, padT } = computeLayout(model, W, H);
  const g = state.graph;

  // generation captions
  for (let gen = 0; gen <= maxGen; gen++) {
    let t = g.genLabels.get(gen);
    if (!t) {
      t = document.createElementNS(SVG_NS, "text");
      t.setAttribute("class", "gen-label");
      t.setAttribute("text-anchor", "middle");
      labelsLayer.appendChild(t);
      g.genLabels.set(gen, t);
    }
    const x = pos.size ? [...pos.values()].find((p) => p.gen === gen) : null;
    if (!x) continue;
    t.setAttribute("x", x.x);
    t.setAttribute("y", 16);
    t.textContent = gen === 0 ? "GEN 0 · SEEDS" : `GEN ${gen}`;
  }

  // champion path
  const cpath = championPath(model);
  const pathEdges = new Set();
  for (let i = 1; i < cpath.length; i++) pathEdges.add(`${cpath[i - 1]}>${cpath[i]}`);
  const pathNodes = new Set(cpath);

  // edges
  const wanted = new Set();
  for (const a of model.agents.values()) {
    const child = pos.get(a.id);
    if (!child) continue;
    a.parents.forEach((pid, idx) => {
      const parent = pos.get(pid);
      if (!parent) return;
      const key = `${pid}>${a.id}`;
      wanted.add(key);
      let el = g.edges.get(key);
      if (!el) {
        el = document.createElementNS(SVG_NS, "path");
        el.setAttribute("class", "edge");
        el.style.opacity = "0";
        edgesLayer.appendChild(el);
        g.edges.set(key, el);
        requestAnimationFrame(() => { el.style.transition = "opacity .7s ease"; el.style.opacity = "1"; });
      }
      const x1 = parent.x + parent.r, y1 = parent.y;
      const x2 = child.x - child.r - 2, y2 = child.y;
      const dx = Math.max(30, (x2 - x1) * 0.5);
      el.setAttribute("d", `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`);
      const cls = "edge" + (a.parents.length > 1 && idx > 0 ? " crossover" : "") + (pathEdges.has(key) ? " champ" : "");
      if (el.getAttribute("class") !== cls) el.setAttribute("class", cls);
    });
  }
  for (const [key, el] of g.edges) {
    if (!wanted.has(key)) { el.remove(); g.edges.delete(key); }
  }

  // nodes
  const wantedNodes = new Set();
  for (const [id, p] of pos) {
    const a = model.agents.get(id);
    wantedNodes.add(id);
    let rec = g.nodes.get(id);
    if (!rec) {
      rec = createNode(id);
      nodesLayer.appendChild(rec.g);
      g.nodes.set(id, rec);
    }
    const tr = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px)`;
    if (rec.g.style.transform !== tr) rec.g.style.transform = tr;

    const cls = ["node", a.status];
    if (a.champion) cls.push("champion");
    if (a.runningExps.size) cls.push("running");
    const clsStr = cls.join(" ");
    if (rec.g.getAttribute("class") !== clsStr) rec.g.setAttribute("class", clsStr);

    rec.dot.setAttribute("r", p.r.toFixed(1));
    rec.hit.setAttribute("r", (p.r + 10).toFixed(1));
    rec.halo.setAttribute("r", p.r.toFixed(1));
    rec.halo.style.stroke = a.runningExps.size ? (GPU_COLORS[a.runningGpu] || "var(--run)") : "";
    rec.ring.setAttribute("r", (p.r + 6).toFixed(1));
    const right = p.side !== "left";
    const ax = (right ? p.r + 8 : -(p.r + 8)).toFixed(1);
    rec.label.setAttribute("x", ax);
    rec.label.setAttribute("y", "-7");
    rec.label.setAttribute("text-anchor", right ? "start" : "end");
    rec.label.textContent = id;
    const showTitle = p.showTitle && a.idea;
    rec.title.setAttribute("x", ax);
    rec.title.setAttribute("y", "13");
    rec.title.setAttribute("text-anchor", right ? "start" : "end");
    const maxChars = Math.min(40, p.titleChars || 0);
    rec.title.textContent = showTitle ? (a.idea.title.length > maxChars ? a.idea.title.slice(0, maxChars - 1).trim() + "…" : a.idea.title) : "";
    rec.cross.setAttribute("transform", `scale(${Math.max(0.8, p.r / 12).toFixed(2)})`);
    updateBadges(rec, a, p.r, p.side, p.showTitle ? 24 : 13);

    const running = a.runningExps.size ? ` · ${a.runningGpu || "GPU"} running` : "";
    const tt = [a.idea ? a.idea.title : id, `${a.status}${a.champion ? " · champion" : ""}${running}`, `${a.exps} experiments · ${a.passes} pass / ${a.fails} fail${a.bestRating ? " · rating " + a.bestRating : ""}`];
    rec.g.dataset.tt = tt.join("|");
    if (pathNodes.has(id) && !a.champion) rec.g.dataset.onPath = "1";
  }
  for (const [id, rec] of g.nodes) {
    if (!wantedNodes.has(id)) { rec.g.remove(); g.nodes.delete(id); }
  }
}

/* -------------------------------------------------------------- chart */

function renderChart(model) {
  const cv = $("chart");
  const W = cv.clientWidth, H = cv.clientHeight;
  if (!W || !H) return;
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  const ctx = cv.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const events = state.events;
  if (!events.length) {
    ctx.fillStyle = "#565b64"; ctx.font = "12px 'IBM Plex Mono', monospace";
    ctx.fillText("waiting for the first verdict…", 16, H / 2);
    return;
  }
  const t0 = ts(events[0]);
  let t1 = ts(events[events.length - 1]);
  if (state.mode === "demo") t1 = Math.max(t1, demo.clock);
  if (t1 - t0 < 60000) t1 = t0 + 60000;

  const padL = 40, padR = 190, padT = 30, padB = 26;
  const iw = W - padL - padR, ih = H - padT - padB;
  const ladder = model.ladder;
  const maxWins = Math.max(2, ...ladder.map((d) => d.wins));
  const x = (t) => padL + ((t - t0) / (t1 - t0)) * iw;
  const y = (v) => padT + ih - (v / maxWins) * ih;

  // grid + y labels
  ctx.font = "10px 'IBM Plex Mono', monospace";
  const yStep = maxWins <= 6 ? 1 : maxWins <= 12 ? 2 : 5;
  for (let v = 0; v <= maxWins; v += yStep) {
    const yy = Math.round(y(v)) + 0.5;
    ctx.strokeStyle = "#171a1f"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(W - padR, yy); ctx.stroke();
    ctx.fillStyle = "#565b64";
    ctx.fillText(String(v), 14, yy + 3);
  }
  // x ticks
  const xTicks = Math.max(3, Math.min(8, Math.floor(iw / 150)));
  for (let i = 0; i <= xTicks; i++) {
    const t = t0 + ((t1 - t0) * i) / xTicks;
    const xx = Math.round(x(t)) + 0.5;
    ctx.strokeStyle = "#14171c";
    ctx.beginPath(); ctx.moveTo(xx, padT); ctx.lineTo(xx, padT + ih); ctx.stroke();
    ctx.fillStyle = "#565b64";
    const label = fmtTime(new Date(t).toISOString());
    ctx.fillText(label, xx - 16, H - 8);
  }
  // axis baseline
  ctx.strokeStyle = "#262a32";
  ctx.beginPath(); ctx.moveTo(padL, Math.round(y(0)) + 0.5); ctx.lineTo(W - padR, Math.round(y(0)) + 0.5); ctx.stroke();

  // verdict rug
  for (const e of events) {
    if (e.kind !== "verdict") continue;
    const p = e.payload || {};
    ctx.strokeStyle = p.pass ? "rgba(70,211,154,.5)" : "rgba(255,107,94,.45)";
    ctx.lineWidth = 1.5;
    const xx = x(ts(e));
    ctx.beginPath(); ctx.moveTo(xx, padT + ih + 3); ctx.lineTo(xx, padT + ih + 8); ctx.stroke();
  }

  if (!ladder.length) {
    ctx.fillStyle = "#565b64"; ctx.font = "12px 'IBM Plex Mono', monospace";
    ctx.fillText("no champion yet", padL + 10, padT + ih / 2);
    return;
  }

  // step line + area
  const pts = [{ t: t0, wins: 0 }];
  for (const d of ladder) {
    pts.push({ t: d.t, wins: d.wins - 1 });
    pts.push({ t: d.t, wins: d.wins });
  }
  const endT = Math.max(t1, ladder[ladder.length - 1].t);
  pts.push({ t: endT, wins: ladder[ladder.length - 1].wins });

  ctx.beginPath();
  ctx.moveTo(x(pts[0].t), y(0));
  for (const p of pts) ctx.lineTo(x(p.t), y(p.wins));
  ctx.lineTo(x(endT), y(0));
  ctx.closePath();
  ctx.fillStyle = "rgba(245,185,66,.055)";
  ctx.fill();

  ctx.beginPath();
  pts.forEach((p, i) => (i ? ctx.lineTo(x(p.t), y(p.wins)) : ctx.moveTo(x(p.t), y(p.wins))));
  ctx.strokeStyle = "#f5b942"; ctx.lineWidth = 1.8;
  ctx.stroke();

  // final marker + word label
  const last = ladder[ladder.length - 1];
  ctx.beginPath(); ctx.arc(x(last.t), y(last.wins), 3.5, 0, Math.PI * 2);
  ctx.fillStyle = "#f5b942"; ctx.fill();
  const bestAgent = model.champion;
  ctx.fillStyle = "#e9e7e2"; ctx.font = "11px 'IBM Plex Mono', monospace";
  const endLabel = bestAgent ? `${bestAgent.id} · ${last.wins} wins` : `${last.wins} wins`;
  ctx.fillText(endLabel, Math.min(x(endT) + 10, W - padR + 10), y(last.wins) + 4);

  // promotion annotations - shortest useful caption, staggered to avoid collisions
  const promoByExp = new Map(model.promotions.map((p) => [p.exp, p]));
  let lastRight = -1e9, row = 0;
  for (const d of ladder) {
    if (d.kind !== "promotion" && d.kind !== "first") continue;
    const promo = promoByExp.get(d.exp);
    const agent = model.agents.get(d.agent);
    const caption = promo && promo.caption ? promo.caption : (agent && agent.idea ? agent.idea.title : `new best: ${d.exp}`);
    const short = caption.length > 42 ? caption.slice(0, 40).trim() + "…" : caption;
    ctx.font = "10.5px 'IBM Plex Sans', sans-serif";
    const tw = ctx.measureText(short).width;
    let lx = clamp(x(d.t) - tw / 2, padL, W - padR - tw);
    row = lx < lastRight + 8 ? (row + 1) % 3 : 0;
    lastRight = lx + tw;
    const ly = Math.max(11, y(d.wins) - 18 - row * 14);
    ctx.strokeStyle = "rgba(245,185,66,.45)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x(d.t), y(d.wins) - 5); ctx.lineTo(x(d.t), ly + 3); ctx.stroke();
    ctx.beginPath(); ctx.arc(x(d.t), y(d.wins), 2.4, 0, Math.PI * 2);
    ctx.fillStyle = "#f5b942"; ctx.fill();
    ctx.fillStyle = "rgba(233,231,226,.92)";
    ctx.fillText(short, lx, ly);
  }
}

/* ------------------------------------------------------------ counters */

function renderCounters(model) {
  const c = model.counters;
  $("c-agents").textContent = c.agents;
  $("c-gpus").innerHTML = `${c.gpus}<em>/${MAX_GPUS}</em>`;
  $("c-gpus").classList.toggle("warn", c.gpus >= MAX_GPUS);
  $("c-spend").textContent = `$${c.spend.toFixed(2)}`;
  $("c-exps").textContent = c.exps;
  $("c-pass").textContent = c.passes;

  const champ = model.champion;
  if (champ) {
    $("best-title").textContent = champ.idea ? champ.idea.title : champ.id;
    const promo = [...model.promotions].reverse().find((p) => p.agent === champ.id);
    const level = promo && promo.level ? ` · ${promo.level}` : "";
    $("best-sub").textContent = `${champ.id}${level} · ${model.counters.wins} matchups won`;
  } else {
    $("best-title").textContent = "waiting for the first verdict";
    $("best-sub").textContent = "nothing has passed the verifier yet";
  }

  const n = model.ladder.length;
  const changes = model.promotions.length;
  $("chart-note").textContent = n
    ? `the best idea has won ${model.counters.wins} matchups · ${changes} change${changes === 1 ? "" : "s"} of leader`
    : "each step up is a new idea taking the lead";
}

function setPill(cls, text) {
  const pill = $("live-pill");
  pill.className = "pill " + cls;
  $("live-text").textContent = text;
}

function updateClock() {
  const d = state.mode === "demo" && demo.clock ? new Date(demo.clock) : new Date();
  const suffix = state.mode === "demo" ? ` · replay ×${SPEED}` : state.mode === "fixture" ? " · fixture" : "";
  $("clock").textContent = d.toLocaleString("en-US", { hour12: false, month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" }) + suffix;
}

/* --------------------------------------------------------------- panel */

function miniMd(src) {
  const lines = String(src || "").split("\n");
  let html = "", inPre = false, inUl = false;
  const closeUl = () => { if (inUl) { html += "</ul>"; inUl = false; } };
  for (const ln of lines) {
    if (ln.startsWith("```")) { closeUl(); html += inPre ? "</pre>" : "<pre>"; inPre = !inPre; continue; }
    if (inPre) { html += esc(ln) + "\n"; continue; }
    const t = ln.trim();
    if (!t) { closeUl(); continue; }
    if (t.startsWith("## ")) { closeUl(); html += `<h2>${esc(t.slice(3))}</h2>`; }
    else if (t.startsWith("# ")) { closeUl(); html += `<h1>${esc(t.slice(2))}</h1>`; }
    else if (t.startsWith("- ")) { if (!inUl) { html += "<ul>"; inUl = true; } html += `<li>${esc(t.slice(2))}</li>`; }
    else { closeUl(); html += `<p>${esc(t)}</p>`; }
  }
  closeUl();
  return html;
}

function agentThumbs(a) {
  const board = state.leaderboard || [];
  const urls = [];
  for (const c of board) {
    if (c.agent_id !== a.id) continue;
    for (const u of c.thumbnails || c.renders || []) if (!urls.includes(u)) urls.push(u);
  }
  return urls.slice(0, 4);
}

function panelHTML(a, model) {
  const stateCls = a.champion ? "champion" : a.status;
  const parents = a.parents.map((p) => `<span class="ln"><span>parent</span><a data-goto="${esc(p)}">${esc(p)}${model.agents.get(p)?.idea ? " · " + esc(model.agents.get(p).idea.title) : ""}</a></span>`).join("");
  const children = a.children.map((c) => `<span class="ln"><span>child</span><a data-goto="${esc(c)}">${esc(c)}${model.agents.get(c)?.idea ? " · " + esc(model.agents.get(c).idea.title) : ""}</a></span>`).join("");
  const verdicts = a.verdicts.slice(-8).reverse().map((v) => `
    <div class="vrow">
      <span class="vexp">${esc(v.exp)}</span>
      <span class="vmeta">${v.rating ? "rating " + v.rating : ""}${v.beats ? " · beat champion" : ""}</span>
      <span class="vbadge ${v.pass ? "pass" : "fail"}">${v.pass ? "pass" : "fail"}</span>
    </div>`).join("");
  const thumbs = agentThumbs(a);
  const skills = a.skills.length
    ? a.skills.map((s) => `<span class="chip skill">${esc(s)}</span>`).join("")
    : `<span class="empty">no skills yet</span>`;

  return `
    <div class="panel-top">
      <div>
        <div class="panel-id">${esc(a.id)} <span class="panel-state ${stateCls}">${a.champion ? "champion" : a.status}</span></div>
      </div>
      <button class="panel-close" id="panel-close" aria-label="close">×</button>
    </div>
    <div class="eyebrow">the idea</div>
    <div class="panel-idea">${esc(a.idea ? a.idea.title : "no idea recorded")}</div>
    <div class="panel-text">${esc(a.idea ? a.idea.text : "")}</div>

    <div class="panel-sec">
      <div class="eyebrow">scoreboard</div>
      <div class="kv">
        <div><b>${a.exps}</b><span>experiments</span></div>
        <div><b>$${a.spend.toFixed(2)}</b><span>spent</span></div>
        <div><b>${a.passes} / ${a.fails}</b><span>pass / fail</span></div>
        <div><b>${a.bestRating || "–"}</b><span>best rating</span></div>
      </div>
    </div>

    <div class="panel-sec">
      <div class="eyebrow">skills</div>
      <div class="chips">${skills}</div>
    </div>

    <div class="panel-sec">
      <div class="eyebrow">lineage</div>
      <div class="lineage">
        ${parents || `<span class="ln"><span>parent</span><span>genesis</span></span>`}
        ${children}
      </div>
    </div>

    <div class="panel-sec">
      <div class="eyebrow">verdicts</div>
      <div class="vlist">${verdicts || `<span class="empty">not judged yet</span>`}</div>
    </div>

    ${thumbs.length ? `<div class="panel-sec"><div class="eyebrow">renders</div><div class="thumbs">${thumbs.map((u) => `<img src="${esc(u)}" alt="verifier render" loading="lazy" onerror="this.remove()"/>`).join("")}</div></div>` : ""}

    <div class="panel-sec">
      <div class="eyebrow">method.md</div>
      <div class="md" id="panel-md"><span class="empty">loading…</span></div>
    </div>`;
}

async function fillMethod(a) {
  const box = $("panel-md");
  if (!box) return;
  const board = state.leaderboard || [];
  const entry = board.find((c) => c.agent_id === a.id && c.method_md) || board.find((c) => c.agent_id === a.id);
  if (entry && entry.method_md) { box.innerHTML = miniMd(entry.method_md); return; }
  const best = a.verdicts.filter((v) => v.pass).slice(-1)[0];
  if (entry && entry.exp_id && state.mode === "live") {
    try {
      const r = await fetch(`/api/runs/${encodeURIComponent(a.id)}/${encodeURIComponent(best ? best.exp : entry.exp_id)}/file?path=${encodeURIComponent("out/method.md")}`);
      if (r.ok) { box.innerHTML = miniMd(await r.text()); return; }
    } catch { /* fall through */ }
  }
  box.innerHTML = `<span class="empty">no method.md for this agent yet</span>`;
}

function openPanel(id) {
  const a = state.model && state.model.agents.get(id);
  if (!a) return;
  state.selected = id;
  $("panel-body").innerHTML = panelHTML(a, state.model);
  $("panel").classList.add("open");
  $("panel").setAttribute("aria-hidden", "false");
  $("scrim").hidden = false;
  $("panel-close").addEventListener("click", closePanel);
  $("panel-body").querySelectorAll("[data-goto]").forEach((el) => {
    el.addEventListener("click", () => openPanel(el.dataset.goto));
  });
  fillMethod(a);
}

function closePanel() {
  state.selected = null;
  $("panel").classList.remove("open");
  $("panel").setAttribute("aria-hidden", "true");
  $("scrim").hidden = true;
}

/* ------------------------------------------------------------ tooltip */

function bindTooltip() {
  const tip = $("tooltip");
  document.addEventListener("mouseover", (e) => {
    const el = e.target.closest("[data-tt]");
    if (!el) { tip.hidden = true; return; }
    const rows = el.dataset.tt.split("|");
    tip.innerHTML = rows.map((r, i) => (i === 0 ? `<div class="tt-title">${esc(r)}</div>` : `<div class="tt-dim">${esc(r)}</div>`)).join("");
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    tip.style.left = Math.min(r.left, innerWidth - 340) + "px";
    tip.style.top = Math.min(r.bottom + 8, innerHeight - 80) + "px";
  });
  document.addEventListener("mouseout", (e) => {
    if (e.target.closest("[data-tt]")) tip.hidden = true;
  });
}

/* --------------------------------------------------------------- boot */

function render() {
  state.model = buildModel();
  renderCounters(state.model);
  renderLegend();
  renderGraph(state.model);
  renderChart(state.model);
  updateClock();
  const src = state.mode === "demo" ? "fixture replay" : state.mode === "fixture" ? "fixture data" : "hub /events";
  $("foot-src").textContent = `zerosearch · ${src} · ${state.events.length} events`;
  $("foot-keys").textContent = state.mode === "demo"
    ? `replay ×${SPEED} · looping · ?speed=N to change`
    : "?demo · ?demo&speed=30 · ?fixture";
}

function bindUI() {
  bindTooltip();
  const svg = $("graph");
  const view = state.view;
  const applyView = () => state.graph.viewport.setAttribute("transform", `translate(${view.x.toFixed(1)} ${view.y.toFixed(1)}) scale(${view.k.toFixed(3)})`);
  svg.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = svg.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const k2 = clamp(view.k * Math.exp(-e.deltaY * 0.0012), 0.5, 5);
    view.x = mx - (mx - view.x) * (k2 / view.k);
    view.y = my - (my - view.y) * (k2 / view.k);
    view.k = k2;
    applyView();
  }, { passive: false });
  let drag = null;
  svg.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, moved: false };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
    view.x = drag.vx + dx; view.y = drag.vy + dy;
    applyView();
  });
  window.addEventListener("pointerup", () => {
    if (drag && drag.moved) {
      state.graph.suppressClick = true;
      setTimeout(() => { state.graph.suppressClick = false; }, 0);
    }
    drag = null;
  });
  svg.addEventListener("dblclick", () => { view.x = 0; view.y = 0; view.k = 1; applyView(); });
  svg.addEventListener("click", (e) => {
    if (state.graph.suppressClick) return;
    const node = e.target.closest(".node");
    if (node) openPanel(node.dataset.id);
  });
  $("scrim").addEventListener("click", closePanel);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePanel(); });
  let raf = 0;
  const onResize = () => {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => { if (state.model) { renderGraph(state.model); renderChart(state.model); } });
  };
  window.addEventListener("resize", onResize);
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(onResize);
    ro.observe($("graph-wrap"));
    ro.observe($("chart-sec"));
  }
}

async function boot() {
  initGraph();
  bindUI();
  setInterval(updateClock, 1000);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => state.model && render());

  if (DEMO) {
    state.mode = "demo";
    setPill("demo", "demo");
    await loadFixture();
    $("replay-bar").hidden = false;
    demoReset();
    requestAnimationFrame(demoFrame);
    return;
  }
  if (FIXTURE_MODE) {
    const fx = await loadFixture();
    state.mode = "fixture";
    state.events = normalizeEvents(fx).sort((a, b) => a.t.localeCompare(b.t));
    state.leaderboard = fx.leaderboard || null;
    setPill("fixture", "fixture");
    render();
    return;
  }
  await poll();
  setInterval(poll, POLL_MS);
}

boot();
