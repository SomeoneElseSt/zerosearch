// zerosearch terminal dashboard — app definition (view/keys), shared with the
// real entry (main.ts) and the screen-capture test harness.
import { split, text, truncate, type AppOptions, type Frame, type Key } from "tui";
import { derive, type Derived } from "./derive.ts";
import { store, startPolling, refreshTranscript, tailState } from "./api.ts";
import { fmtMoney } from "./format.ts";
import { C } from "./draw.ts";
import * as overview from "./views/overview.ts";
import * as agents from "./views/agents.ts";
import * as lineage from "./views/lineage.ts";
import * as findings from "./views/findings.ts";

const DEADLINE = new Date("2026-12-06T19:00:00Z"); // 11:00 PST, same as the web UI
const ATTENTION_WINDOW_MS = 2 * 60 * 60 * 1000;
export const VIEWS = ["overview", "agents", "lineage", "findings"] as const;
const LABELS: Record<(typeof VIEWS)[number], string> = { overview: "Overview", agents: "Agents", lineage: "Lineage", findings: "Findings" };

export const ui = {
	view: 0,
	S: null as Derived | null,
	frame: null as Frame | null,
	stop: () => {},
};

export function redraw() {
	if (store.events.length) ui.S = derive(store.events, store.snapshots);
	ui.frame?.redraw();
}

function header(frame: Frame, rect: { x: number; y: number; columns: number; rows: number }, S: Derived | null) {
	let x = rect.x + 1;
	text(frame, x, rect.y, "zerosearch", { bold: true });
	x += 12;
	for (const [i, name] of VIEWS.entries()) {
		const on = ui.view === i;
		const s = ` ${i + 1} ${LABELS[name]} `;
		text(frame, x, rect.y, s, on ? { inverse: true, bold: true } : { fg: C.muted });
		x += s.length + 1;
	}
	const modeText = store.mode === "live" ? "● live" : store.mode === "connecting" ? "○ connecting" : "○ reconnecting";
	const modeSt = { fg: store.mode === "live" ? C.green : C.amber };
	const checked = store.lastChecked ? ` checked ${store.lastChecked.toLocaleTimeString()} ` : "";
	const right = `${S?.killswitch ? "KILLSWITCH ON" : "killswitch off"} · ${modeText} · ${store.events.length} events ·${checked}`;
	text(frame, rect.x + rect.columns - right.length - 1, rect.y, right, modeSt);
	if (S?.killswitch) text(frame, rect.x + rect.columns - right.length - 1, rect.y, "KILLSWITCH ON", { fg: C.red, bold: true });

	// attention banner row under the header (recent warn/critical events only)
	const recent = (S?.attention || []).filter((e) => Date.now() - Date.parse(e.t) < ATTENTION_WINDOW_MS).sort((a, b) => b.t.localeCompare(a.t));
	const row = rect.y + 1;
	if (recent.length) {
		const e = recent[0];
		const crit = recent.some((a) => a.payload?.severity === "critical");
		const p = e.payload || {};
		text(frame, rect.x, row, truncate(` ⚠ ${recent.length} attention · ${p.source || "System"}: ${p.message || "attention required"}${p.fix ? ` — fix: ${p.fix}` : ""}`, rect.columns - 2),
			crit ? { fg: C.red, bg: C.redBg, bold: true } : { fg: C.amber, bg: C.amberBg });
	} else {
		text(frame, rect.x, row, "─".repeat(rect.columns), { fg: C.line });
	}
}

function footer(frame: Frame, y: number, columns: number, S: Derived | null) {
	const left = DEADLINE.getTime() - Date.now();
	const countdown = left > 0 ? `${Math.floor(left / 3.6e6)}h ${Math.floor((left % 3.6e6) / 6e4)}m to deadline` : "deadline reached";
	const billed = S?.billing;
	const spentTotal = billed ? billed.total : S?.spent;
	const spendCap = billed?.cap || 400; // launch global cap (05:32Z resume)
	const mid = S ? `spent ${fmtMoney(spentTotal || 0)}/$${spendCap}${billed ? "" : " est."} · gpu ${S.gpuNow}/8 · ${countdown}` : countdown;
	const s = ` ${mid}  ·  1-4/tab views · ↑↓/pgdn scroll · ←→ filter · r refresh · q quit `;
	text(frame, 0, y, truncate(s, columns), { fg: C.muted });
	if (store.lastError) text(frame, Math.max(0, columns - 12), y, " api error ", { fg: C.red });
}

function view(frame: Frame) {
	ui.frame = frame;
	const [headRect, bodyRect, footRect] = split(frame.rect, "rows", [2, -1, 1]);
	header(frame, headRect, ui.S);
	const S = ui.S;
	if (!S) {
		text(frame, bodyRect.x + 2, bodyRect.y + 2, store.lastError || "connecting to the run…", { fg: C.amber });
		text(frame, bodyRect.x + 2, bodyRect.y + 3, "read-only · polling the live hub every 5s", { fg: C.muted });
	} else if (ui.view === 1) {
		agents.draw(frame, bodyRect, S, tailState());
		const sid = agents.selectedId(S);
		if (sid !== "__main") void refreshTranscript(sid, () => ui.frame?.redraw());
	} else if (ui.view === 2) {
		lineage.draw(frame, bodyRect, S);
	} else if (ui.view === 3) {
		findings.draw(frame, bodyRect, S);
	} else {
		overview.draw(frame, bodyRect, S);
	}
	footer(frame, footRect.y, frame.rect.columns, S);
}

// The scroll step for a page; the views clamp it to their real content height.
const pageRows = () => Math.max(5, (ui.frame?.rect.rows ?? 24) - 12);

function keys(key: Key) {
	if (key.name === "char" && "1234".includes(key.text)) {
		ui.view = Number(key.text) - 1;
		return true;
	}
	if (key.name === "tab" && !key.ctrl && !key.alt) {
		ui.view = (ui.view + (key.shift ? VIEWS.length - 1 : 1)) % VIEWS.length;
		return true;
	}
	if (key.name === "char" && key.text === "q" && !key.ctrl) {
		ui.stop();
		return true;
	}
	if (key.name === "char" && key.text === "r" && !key.ctrl) {
		redraw();
		return true;
	}
	const S = ui.S;
	if (!S) return false;
	if (ui.view === 1) return agents.handleKey(key, pageRows(), S.agents.size + 1);
	if (ui.view === 2) return lineage.handleKey(key, pageRows(), S.agents.size * 3 + 8);
	if (ui.view === 3) return findings.handleKey(key, pageRows(), S.findings.length + S.selections.length);
	return overview.handleKey(key, pageRows(), S.events.length);
}

export const options: AppOptions = { view, keys, mouse: false };

export function start() {
	startPolling(redraw);
	setInterval(redraw, 10000); // relative-time labels + deadline countdown
}
