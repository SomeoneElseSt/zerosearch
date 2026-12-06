/* zerosearch lab web UI: agents + loop checklist, per-agent chat, findings, task graph.
 * Talks only to /api/* (the zslab-web proxy injects the hub token). No fixtures. */

const POLL = {
  agents: 3000,
  agentLoops: 5000,
  selected: 1500,
  tasks: 6000,
  findings: 6000,
};
const MAX_STREAM_RECORDS = 4000;
const LONG_USER_MESSAGE = 600;
const TOOL_RESULT_LIMIT = 20000;

const state = {
  hub: { url: false, auth: false, reachable: false },
  loopDef: null,
  agents: [],
  agentLoops: new Map(),
  tasks: [],
  findings: [],
  selected: null,
  launch: null,
  streamRecords: [],
  streamLast: 0,
  loopLog: [],
  messages: [],
  messagesLast: 0,
  sideTab: "findings",
  showDuplicates: false,
  highlightTask: null,
};

const $ = (sel) => document.querySelector(sel);

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function emptyNode(text) {
  return el("div", "empty", text);
}

function asList(value, key) {
  if (Array.isArray(value)) return value;
  if (value && Array.isArray(value[key])) return value[key];
  if (value && Array.isArray(value.items)) return value.items;
  return [];
}

function timeKey(t) {
  if (typeof t === "number") return t < 1e12 ? t * 1000 : t;
  if (typeof t === "string") {
    const parsed = Date.parse(t);
    return Number.isNaN(parsed) ? 0 : parsed;
  }
  return 0;
}

async function api(path, options) {
  const res = await fetch(`/api/${path}`, options);
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  const type = res.headers.get("content-type") || "";
  return type.includes("json") ? res.json() : res.text();
}

function setHubState(reachable) {
  state.hub.reachable = reachable;
  const status = $("#hub-status");
  status.innerHTML = "";
  const dot = el("span", "dot");
  const label = el("span", "hub-label");
  if (!state.hub.url) {
    dot.classList.add("down");
    label.textContent = "hub not configured";
  } else if (!reachable) {
    dot.classList.add("down");
    label.textContent = "hub unreachable";
  } else {
    dot.classList.add("live");
    label.textContent = "hub connected";
  }
  status.append(dot, label);
}

/* ---------- agents ---------- */

const PLACEHOLDER_LAUNCH = /smoke|test/i;

// lab-<launch>-director / lab-<launch>-r07 -> lab-<launch>; a bare id is its own launch.
function launchOf(id) {
  if (!id) return null;
  const match = String(id).match(/^(lab-.+?)-(?:director|r\d+)$/);
  return match ? match[1] : String(id);
}

function isPlaceholderLaunch(launch) {
  return PLACEHOLDER_LAUNCH.test(launch || "");
}

function idInLaunch(id) {
  return !state.launch || launchOf(id) === state.launch;
}

function agentInLaunch(agent) {
  return idInLaunch(agent.id);
}

function computeLaunches() {
  const byLaunch = new Map();
  for (const agent of state.agents) {
    const id = launchOf(agent.id);
    if (!id) continue;
    const entry = byLaunch.get(id) || { id, hasDirector: false, newest: 0, count: 0 };
    entry.count += 1;
    if (agent.role === "director") entry.hasDirector = true;
    entry.newest = Math.max(entry.newest, timeKey(agent.started_at));
    byLaunch.set(id, entry);
  }
  return [...byLaunch.values()].sort((a, b) => b.newest - a.newest);
}

function defaultLaunch(launches) {
  const real = launches.filter((launch) => !isPlaceholderLaunch(launch.id));
  const pool = real.length ? real : launches;
  const withDirector = pool.find((launch) => launch.hasDirector);
  return (withDirector || pool[0])?.id || null;
}

function renderLaunchSelect(launches) {
  const select = $("#launch-select");
  const visible = launches.filter((launch) => !isPlaceholderLaunch(launch.id) || launch.id === state.launch);
  select.innerHTML = "";
  for (const launch of visible) {
    const option = document.createElement("option");
    option.value = launch.id;
    option.textContent = `${launch.id} (${launch.count})${launch.hasDirector ? "" : " · no director"}`;
    select.append(option);
  }
  if (state.launch) select.value = state.launch;
}

function onLaunchChange(event) {
  state.launch = event.target.value || null;
  if (state.selected && launchOf(state.selected) !== state.launch) selectAgent(null);
  renderAgents();
  renderChatHead();
  renderSide();
}

function orderedAgents() {
  return [...state.agents].sort((a, b) => {
    const da = a.role === "director" ? 0 : 1;
    const db = b.role === "director" ? 0 : 1;
    if (da !== db) return da - db;
    return String(a.id).localeCompare(String(b.id));
  });
}

function taskById(id) {
  return state.tasks.find((t) => t.id === id) || null;
}

function loopSteps() {
  return state.loopDef?.steps?.map((s) => ({ id: s.id, title: s.title || s.id })) || [];
}

function agentStepList(agent, loopState) {
  const defs = loopSteps();
  if (defs.length) return defs;
  const ids = [...(loopState?.steps_done || [])];
  if (loopState?.current_step && !ids.includes(loopState.current_step)) ids.push(loopState.current_step);
  return ids.map((id) => ({ id, title: id }));
}

function renderAgents() {
  const list = $("#agents-list");
  list.innerHTML = "";
  const agents = orderedAgents().filter(agentInLaunch);
  $("#agent-count").textContent = agents.length ? String(agents.length) : "";
  if (!agents.length) {
    list.appendChild(emptyNode("No agents yet."));
    return;
  }
  for (const agent of agents) list.appendChild(renderAgentCard(agent));
}

function loopStateFor(agent) {
  return state.agentLoops.get(agent.id) || {
    cycle: agent.cycle,
    steps_done: agent.steps_done || [],
    current_step: agent.current_step,
    log: [],
  };
}

function renderAgentCard(agent) {
  const loopState = loopStateFor(agent);
  const card = el("div", "agent-card" + (agent.id === state.selected ? " selected" : ""));
  card.onclick = () => selectAgent(agent.id);

  const top = el("div", "agent-top");
  top.append(el("span", "agent-name", agent.id));
  const role = el("span", "agent-role" + (agent.role === "director" ? " director" : ""), agent.role || "agent");
  top.append(role);
  top.append(el("span", "agent-status", agent.status || ""));
  card.append(top);

  const task = taskById(agent.task_id);
  const taskLabel = task ? task.title : agent.task_id || "no task";
  card.append(el("div", "agent-task", taskLabel));

  const cycle = loopState?.cycle;
  const cycleRow = el("div", "cycle-tag", cycle != null ? `cycle ${cycle}` : "");
  card.append(cycleRow);

  const steps = el("div", "steps");
  const done = new Set(loopState?.steps_done || []);
  for (const step of agentStepList(agent, loopState)) {
    let cls = "step";
    let icon = "·";
    if (done.has(step.id)) {
      cls += " done";
      icon = "✓";
    } else if (loopState?.current_step === step.id) {
      cls += " current";
      icon = "▸";
    }
    const row = el("div", cls);
    row.append(el("span", "step-icon", icon), el("span", "step-title", step.title));
    steps.append(row);
  }
  card.append(steps);
  return card;
}

async function refreshAgents() {
  const agents = asList(await api("agents"), "agents");
  state.agents = agents;
  setHubState(true);
  const launches = computeLaunches();
  if (!state.launch || !launches.some((launch) => launch.id === state.launch)) state.launch = defaultLaunch(launches);
  if (state.selected && launchOf(state.selected) !== state.launch) selectAgent(null);
  renderLaunchSelect(launches);
  renderAgents();
}

async function refreshAgentLoops() {
  const results = await Promise.allSettled(
    state.agents.map(async (agent) => [agent.id, await api(`loop/${encodeURIComponent(agent.id)}`)]),
  );
  for (const result of results) {
    if (result.status !== "fulfilled") continue;
    const [id, loopState] = result.value;
    state.agentLoops.set(id, loopState);
    if (id === state.selected) state.loopLog = loopState.log || [];
  }
  renderAgents();
  if (state.selected) {
    renderChatHead();
    renderThread();
  }
}

function selectAgent(id) {
  if (id === state.selected) return;
  state.selected = id;
  history.replaceState(null, "", id ? `#agent=${encodeURIComponent(id)}` : location.pathname);
  state.streamRecords = [];
  state.streamLast = 0;
  state.messages = [];
  state.messagesLast = 0;
  state.loopLog = [];
  renderAgents();
  renderChatHead();
  renderThread();
  renderSide();
  if (id) refreshSelected();
}

/* ---------- chat ---------- */

function renderChatHead() {
  const agent = state.agents.find((a) => a.id === state.selected) || null;
  const loopState = agent ? loopStateFor(agent) : null;
  const title = $("#chat-title");
  const meta = $("#chat-meta");
  const stepEl = $("#chat-step");
  if (!agent) {
    title.textContent = "Select an agent";
    meta.textContent = "";
    stepEl.textContent = "";
    $("#message-input").disabled = true;
    $("#send-button").disabled = true;
    return;
  }
  title.textContent = agent.id;
  const task = taskById(agent.task_id);
  const parts = [agent.role || "agent", agent.status || "unknown"];
  if (loopState?.cycle != null) parts.push(`cycle ${loopState.cycle}`);
  if (task) parts.push(task.title);
  else if (agent.task_id) parts.push(agent.task_id);
  meta.textContent = parts.join(" · ");
  stepEl.textContent = loopState?.current_step ? `step: ${loopState.current_step}` : "";
  $("#message-input").disabled = false;
  $("#send-button").disabled = false;
}

function contentText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((block) => block && block.type === "text")
    .map((block) => block.text || "")
    .join("");
}

function appendSeg(assistant, index, type, delta) {
  let seg = assistant.segs.get(index);
  if (!seg) {
    seg = { type, text: "" };
    assistant.segs.set(index, seg);
  }
  seg.text += delta;
}

function setSeg(assistant, index, type, text) {
  assistant.segs.set(index, { type, text: text || "" });
}

function findLast(items, predicate) {
  for (let i = items.length - 1; i >= 0; i -= 1) {
    if (predicate(items[i])) return items[i];
  }
  return null;
}

function streamRecord(entry) {
  const record = entry.record || {};
  if (record.record && typeof record.record === "object" && record.record.type) return record.record;
  return record;
}

function buildStreamItems() {
  const items = [];
  let assistant = null;
  for (const entry of state.streamRecords) {
    const rec = streamRecord(entry);
    const t = entry.t;
    if (rec.type === "message_start") {
      const message = rec.message || {};
      if (message.role === "user") {
        const text = contentText(message.content);
        if (text.trim()) items.push({ kind: "user", t, text });
        assistant = null;
      } else if (message.role === "assistant") {
        assistant = { kind: "assistant", t, segs: new Map() };
        items.push(assistant);
      }
      continue;
    }
    if (rec.type === "message_update") {
      if (!assistant) {
        assistant = { kind: "assistant", t, segs: new Map() };
        items.push(assistant);
      }
      const ev = rec.assistantMessageEvent || {};
      if (ev.type === "text_delta") appendSeg(assistant, ev.contentIndex, "text", ev.delta || "");
      else if (ev.type === "thinking_delta") appendSeg(assistant, ev.contentIndex, "thinking", ev.delta || "");
      else if (ev.type === "text_end") setSeg(assistant, ev.contentIndex, "text", ev.content);
      else if (ev.type === "thinking_end") setSeg(assistant, ev.contentIndex, "thinking", ev.content);
      else if (ev.type === "error") items.push({ kind: "event", t, text: `model error: ${ev.error || ev.reason || "unknown"}` });
      continue;
    }
    if (rec.type === "tool_execution_start") {
      items.push({ kind: "tool", t, id: rec.toolCallId, name: rec.toolName, args: rec.args, running: true });
      assistant = null;
      continue;
    }
    if (rec.type === "tool_execution_end") {
      const tool = findLast(items, (item) => item.kind === "tool" && item.id === rec.toolCallId);
      if (tool) {
        tool.result = rec.result;
        tool.isError = rec.isError;
        tool.durationMs = rec.durationMs;
        tool.running = false;
      } else {
        items.push({ kind: "tool", t, id: rec.toolCallId, name: rec.toolName, args: {}, result: rec.result, isError: rec.isError });
      }
      continue;
    }
    if (rec.type === "agent_start") items.push({ kind: "event", t, text: "agent run started" });
    else if (rec.type === "agent_settled") items.push({ kind: "event", t, text: rec.aborted ? "agent run aborted" : "agent idle" });
    else if (rec.type === "compaction_start") items.push({ kind: "event", t, text: `compacting (${rec.reason || "auto"})` });
    else if (rec.type === "compaction_end") items.push({ kind: "event", t, text: "compaction finished" });
  }
  return items;
}

function mergeTimeline() {
  const stream = buildStreamItems();
  const loops = state.loopLog.map((entry) => ({ kind: "loop", ...entry }));
  const operator = state.messages.map((message) => ({ kind: "operator", ...message }));
  const all = [...stream, ...loops, ...operator];
  all.forEach((item, index) => {
    item._order = index;
  });
  all.sort((a, b) => timeKey(a.t) - timeKey(b.t) || a._order - b._order);
  return all;
}

function toolHint(tool) {
  const args = tool.args || {};
  return args.command || args.path || args.pattern || args.query || args.url || "";
}

function resultText(result) {
  if (!result) return "";
  if (typeof result === "string") return result;
  const text = contentText(result.content);
  if (text) return text;
  return JSON.stringify(result, null, 2);
}

function truncate(text, limit) {
  if (!text || text.length <= limit) return text;
  return `${text.slice(0, limit)}\n… (${text.length - limit} more chars)`;
}

function renderThreadItem(item, index) {
  if (item.kind === "user") {
    if (item.text.length <= LONG_USER_MESSAGE) return el("div", "msg msg-user", item.text);
    const details = el("details", "msg msg-user");
    details.dataset.key = `${index}:prompt`;
    details.append(el("summary", null, `prompt (${item.text.length} chars)`));
    details.append(el("div", null, item.text));
    return details;
  }
  if (item.kind === "assistant") {
    const wrap = el("div", "msg msg-assistant");
    const segs = [...item.segs.entries()].sort((a, b) => a[0] - b[0]);
    for (const [segIndex, seg] of segs) {
      if (!seg.text.trim()) continue;
      if (seg.type === "thinking") {
        const details = el("details", "thinking");
        details.dataset.key = `${index}:think:${segIndex}`;
        details.append(el("summary", null, "thinking…"));
        details.append(el("div", "thinking-text", seg.text));
        wrap.append(details);
      } else {
        wrap.append(el("div", "assistant-text", seg.text));
      }
    }
    return wrap.childNodes.length ? wrap : null;
  }
  if (item.kind === "tool") {
    const details = el("details", "tool" + (item.isError ? " error" : ""));
    details.dataset.key = `${index}:tool`;
    const summary = el("summary");
    summary.append(el("span", "tool-name", item.name || "tool"));
    const hint = toolHint(item);
    if (hint) summary.append(el("span", "tool-hint", String(hint).split("\n")[0]));
    summary.append(el("span", "tool-time", item.running ? "running…" : item.durationMs != null ? `${item.durationMs} ms` : "done"));
    details.append(summary);
    const body = el("div", "tool-body");
    if (item.args && Object.keys(item.args).length) {
      const argsBlock = el("div");
      argsBlock.append(el("div", "tool-label", "arguments"));
      argsBlock.append(el("pre", null, JSON.stringify(item.args, null, 2)));
      body.append(argsBlock);
    }
    const output = truncate(resultText(item.result), TOOL_RESULT_LIMIT);
    if (output) {
      const resultBlock = el("div");
      resultBlock.append(el("div", "tool-label", item.isError ? "error" : "result"));
      resultBlock.append(el("pre", null, output));
      body.append(resultBlock);
    }
    if (body.childNodes.length) details.append(body);
    return details;
  }
  if (item.kind === "loop") {
    const line = el("div", "sys-line " + (item.ok ? "ok" : "fail"));
    line.append(el("span", "sys-mark", item.ok ? "✓" : "✗"));
    line.append(el("span", "sys-step", item.step || "step"));
    line.append(el("span", "sys-cycle", item.cycle != null ? `c${item.cycle}` : ""));
    if (item.ok) {
      if (item.entry) line.append(el("span", "entry-text", String(item.entry).slice(0, 180)));
    } else {
      const failed = (item.failed || []).map((f) => f.name || f.question || f).join(", ");
      line.append(el("span", "sys-detail", failed ? `failed: ${failed}` : "rejected"));
    }
    return line;
  }
  if (item.kind === "operator") {
    const bubble = el("div", "msg msg-operator");
    bubble.append(el("span", "from", item.from || "operator"));
    bubble.append(el("span", null, item.text || ""));
    return bubble;
  }
  if (item.kind === "event") return el("div", "event-line", item.text || "");
  return null;
}

function renderThread() {
  const thread = $("#thread");
  const openKeys = new Set([...thread.querySelectorAll("details[open]")].map((d) => d.dataset.key));
  const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
  thread.innerHTML = "";
  const items = mergeTimeline();
  if (!items.length) {
    thread.appendChild(emptyNode(state.selected ? "Waiting for activity…" : "Pick an agent on the left to follow its loop and chat."));
    return;
  }
  items.forEach((item, index) => {
    const node = renderThreadItem(item, index);
    if (!node) return;
    if (node.matches?.("details") && openKeys.has(node.dataset.key)) node.open = true;
    node.querySelectorAll?.("details[data-key]").forEach((d) => {
      if (openKeys.has(d.dataset.key)) d.open = true;
    });
    thread.append(node);
  });
  if (nearBottom) thread.scrollTop = thread.scrollHeight;
}

async function refreshSelected() {
  if (!state.selected) return;
  const id = encodeURIComponent(state.selected);
  const [stream, messages, loopState] = await Promise.allSettled([
    api(`agents/${id}/stream?after=${state.streamLast}`),
    api(`agents/${id}/messages?after=${state.messagesLast}`),
    api(`loop/${id}`),
  ]);
  let changed = false;
  if (stream.status === "fulfilled") {
    const records = asList(stream.value, "records");
    for (const record of records) state.streamRecords.push(record);
    if (state.streamRecords.length > MAX_STREAM_RECORDS) {
      state.streamRecords = state.streamRecords.slice(-MAX_STREAM_RECORDS);
    }
    const lastSeq = stream.value?.last_seq;
    if (lastSeq != null) state.streamLast = lastSeq;
    else if (records.length) state.streamLast = records[records.length - 1].seq ?? state.streamLast;
    changed = changed || records.length > 0;
  }
  if (messages.status === "fulfilled") {
    const incoming = asList(messages.value, "messages");
    for (const message of incoming) {
      if (!state.messages.some((m) => m.seq != null && m.seq === message.seq)) state.messages.push(message);
    }
    const lastSeq = messages.value?.last_seq;
    if (lastSeq != null) state.messagesLast = lastSeq;
    else if (incoming.length) state.messagesLast = incoming[incoming.length - 1].seq ?? state.messagesLast;
    changed = changed || incoming.length > 0;
  }
  if (loopState.status === "fulfilled") {
    state.agentLoops.set(state.selected, loopState.value);
    state.loopLog = loopState.value.log || [];
    changed = true;
    renderChatHead();
  }
  if (changed) renderThread();
}

async function sendMessage(event) {
  event.preventDefault();
  if (!state.selected) return;
  const input = $("#message-input");
  const text = input.value.trim();
  if (!text) return;
  const id = encodeURIComponent(state.selected);
  try {
    await api(`agents/${id}/messages`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text, from: "operator" }),
    });
  } catch (error) {
    setHubState(false);
    $("#chat-meta").textContent = `send failed: ${error.message}`;
    return;
  }
  input.value = "";
  await refreshSelected();
}

/* ---------- findings + tasks ---------- */

const NOVELTY_THRESHOLD = 0.5;

function probability(value) {
  if (typeof value === "number") return value;
  if (typeof value === "boolean") return value ? 1 : 0;
  return 0;
}

function findingIsNovel(finding) {
  return probability(finding.novel) >= NOVELTY_THRESHOLD;
}

function findingIsWedge(finding) {
  return probability(finding.wedge) >= NOVELTY_THRESHOLD;
}

function findingIsDuplicate(finding) {
  return !findingIsNovel(finding);
}

function renderFindings() {
  const body = $("#side-body");
  body.innerHTML = "";
  const toggle = el("label", "toggle-row");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = state.showDuplicates;
  checkbox.onchange = () => {
    state.showDuplicates = checkbox.checked;
    renderSide();
  };
  toggle.append(checkbox, el("span", null, "show duplicates"));
  body.append(toggle);

  let findings = state.findings.filter((finding) => idInLaunch(finding.agent_id));
  if (!state.showDuplicates) findings = findings.filter((f) => !findingIsDuplicate(f));
  findings = [...findings].sort((a, b) => {
    const na = findingIsNovel(a) ? 0 : 1;
    const nb = findingIsNovel(b) ? 0 : 1;
    return na - nb;
  });
  if (!findings.length) {
    body.append(emptyNode("No findings yet."));
    return;
  }
  for (const finding of findings) {
    const card = el("div", "finding" + (findingIsWedge(finding) ? " wedge" : ""));
    card.onclick = () => {
      if (finding.agent_id) selectAgent(finding.agent_id);
      if (finding.task_id) {
        state.highlightTask = finding.task_id;
        state.sideTab = "tasks";
        renderSide();
      }
    };
    card.append(el("div", "finding-title", finding.title || finding.id || "finding"));
    if (finding.summary) card.append(el("div", "finding-summary", finding.summary));

    const meta = el("div", "finding-meta");
    if (findingIsNovel(finding)) meta.append(el("span", "badge novel", "novel"));
    if (findingIsWedge(finding)) meta.append(el("span", "badge wedge", "wedge"));
    if (findingIsDuplicate(finding)) meta.append(el("span", "badge dup", "duplicate"));
    if (finding.duplicate_of) meta.append(el("span", null, `near ${finding.duplicate_of}`));
    if (finding.task_id) meta.append(el("span", null, finding.task_id));
    if (finding.agent_id) meta.append(el("span", null, finding.agent_id));
    card.append(meta);
    body.append(card);
  }
}

function taskChildren(id) {
  return state.tasks.filter((t) => (t.source_task_ids || []).includes(id));
}

function taskDepth(task, seen = new Set()) {
  if (seen.has(task.id)) return 0;
  seen.add(task.id);
  const parents = task.source_task_ids || [];
  if (!parents.length) return 0;
  let depth = 0;
  for (const parentId of parents) {
    const parent = taskById(parentId);
    if (parent) depth = Math.max(depth, taskDepth(parent, seen) + 1);
  }
  return depth;
}

function renderTaskNode(task) {
  const node = el("div", "task-node" + (taskDepth(task) > 0 ? " child" : ""));
  if (task.id === state.highlightTask) node.style.outline = "2px solid var(--blue)";
  node.append(el("div", "task-title", task.title || task.id));
  const meta = el("div", "task-meta");
  meta.append(el("span", "status " + (task.status || "open"), task.status || "open"));
  meta.append(el("span", null, task.id));
  if (task.agent_id) meta.append(el("span", null, task.agent_id));
  if ((task.source_task_ids || []).length) meta.append(el("span", null, `← ${task.source_task_ids.join(", ")}`));
  node.append(meta);
  if (task.brief) node.append(el("div", "finding-summary", task.brief));
  return node;
}

function renderTasks() {
  const body = $("#side-body");
  body.innerHTML = "";
  const tasks = state.tasks.filter((task) => idInLaunch(task.created_by) || idInLaunch(task.agent_id));
  if (!tasks.length) {
    body.append(emptyNode("No tasks yet."));
    return;
  }
  const ids = new Set(tasks.map((t) => t.id));
  const roots = tasks.filter((t) => !(t.source_task_ids || []).some((id) => ids.has(id)));
  const rest = tasks.filter((t) => !roots.includes(t));
  for (const task of [...roots, ...rest]) body.append(renderTaskNode(task));
}

function renderSide() {
  document.querySelectorAll(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.tab === state.sideTab));
  if (state.sideTab === "findings") renderFindings();
  else renderTasks();
}

async function refreshTasks() {
  state.tasks = asList(await api("tasks"), "tasks");
  if (state.sideTab === "tasks") renderSide();
}

async function refreshFindings() {
  state.findings = asList(await api("findings"), "findings");
  if (state.sideTab === "findings") renderSide();
}

/* ---------- boot ---------- */

async function checkHealth() {
  try {
    const health = await api("health");
    state.hub.url = Boolean(health.hub);
    state.hub.auth = Boolean(health.auth);
    setHubState(Boolean(health.hub));
  } catch {
    setHubState(false);
  }
}

async function refreshLoopDef() {
  state.loopDef = await api("loop");
}

function safeRefresh(fn) {
  return async () => {
    try {
      await fn();
      setHubState(true);
    } catch (error) {
      console.warn(`${fn.name} failed:`, error.message);
      setHubState(false);
    }
  };
}

async function init() {
  await checkHealth();
  await Promise.allSettled([
    safeRefresh(refreshLoopDef)(),
    safeRefresh(refreshAgents)(),
    safeRefresh(refreshTasks)(),
    safeRefresh(refreshFindings)(),
  ]);
  const params = new URLSearchParams(location.hash.slice(1));
  if (params.get("tab") === "tasks") state.sideTab = "tasks";
  const deepLink = params.get("agent");
  if (deepLink && state.agents.some((agent) => agent.id === deepLink)) {
    state.launch = launchOf(deepLink);
    renderLaunchSelect(computeLaunches());
  }
  renderAgents();
  renderChatHead();
  renderThread();
  renderSide();
  if (deepLink && state.agents.some((agent) => agent.id === deepLink)) selectAgent(deepLink);

  setInterval(safeRefresh(refreshAgents), POLL.agents);
  setInterval(safeRefresh(refreshAgentLoops), POLL.agentLoops);
  setInterval(safeRefresh(refreshSelected), POLL.selected);
  setInterval(safeRefresh(refreshTasks), POLL.tasks);
  setInterval(safeRefresh(refreshFindings), POLL.findings);
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.sideTab = tab.dataset.tab;
    renderSide();
  });
});
$("#composer").addEventListener("submit", sendMessage);
$("#launch-select").addEventListener("change", onLaunchChange);

init();
