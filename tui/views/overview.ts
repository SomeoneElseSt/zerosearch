// Overview: killswitch/status, agents by status, spend vs $150 cap, champion,
// verdict counts, recent attention events + activity feed.
import { drawMeter, split, text, truncate, type Frame, type Key, type Rect, type StyleInput } from "tui";
import type { Derived } from "../derive.ts";
import { ago, describe, fmtMoney, isMainEvent, shortId, gpuKey } from "../format.ts";
import { C, L, panel, scrollList, clampScroll, type Line } from "../draw.ts";

const GPU_CAP = 8;
const SPEND_CAP = 400; // launch global cap (05:32Z resume) — /api/billing `cap` overrides when present
const ACTIVITY_LIMIT = 100;
const ATTENTION_WINDOW_MS = 2 * 60 * 60 * 1000;

export const state = { scroll: 0 };

export function handleKey(key: Key, rows: number, total: number) {
	if (key.name === "up" || key.text === "k") state.scroll -= 1;
	else if (key.name === "down" || key.text === "j") state.scroll += 1;
	else if (key.name === "pageup") state.scroll -= rows;
	else if (key.name === "pagedown") state.scroll += rows;
	else if (key.name === "home") state.scroll = 0;
	else if (key.name === "end") state.scroll = total;
	else return false;
	return true;
}

function statCard(frame: Frame, rect: Rect, label: string, value: string, sub: string, subSt: StyleInput = { fg: C.muted }) {
	const inner = panel(frame, rect, label, { fg: C.muted });
	if (inner.rows < 1) return;
	text(frame, inner.x, inner.y, value, { bold: true });
	if (inner.rows > 1) text(frame, inner.x, inner.y + 1, sub, subSt);
}

function activityLines(S: Derived): Line[] {
	const lines: Line[] = [];
	for (const e of S.events.slice(-ACTIVITY_LIMIT).reverse()) {
		const [what, detail] = describe(e);
		const main = isMainEvent(e);
		const sev = e.kind === "attention" ? (e.payload?.severity === "critical" ? C.red : C.amber) : null;
		const who = main ? "main" : shortId(e.agent_id || "?");
		lines.push(L(`${ago(e.t, S.now).padEnd(8)} ${who.padEnd(11)} ${what}`, sev ? { fg: sev } : main ? { fg: C.violet } : undefined));
		if (detail) lines.push(L(`${"".padEnd(8)} ${"".padEnd(11)} ${detail}`, sev ? { fg: sev, dim: true } : { fg: C.muted }));
	}
	return lines;
}

export function draw(frame: Frame, rect: Rect, S: Derived) {
	const [statsRect, bodyRect] = split(rect, "rows", [6, -1], 1);
	const cards = split(statsRect, "columns", [-1, -1, -1, -1, -1, -1], 1);
	const ags = [...S.agents.values()];
	const byStatus = (s: string) => ags.filter((a) => a.status === s).length;

	statCard(frame, cards[0], "agents running", `${byStatus("running")} / ${ags.length}`, `${byStatus("finished")} finished · ${byStatus("killed")} killed`);
	statCard(frame, cards[1], "gpus in use", `${S.gpuNow} / ${GPU_CAP}`, Object.entries(S.byGpu).map(([g, n]) => `${gpuKey(g)}×${n}`).join(" ") || "no runs yet");
	if (cards[1].rows > 4) drawMeter(frame, { x: cards[1].x + 1, y: cards[1].y + 4, columns: cards[1].columns - 2, rows: 1 }, S.gpuNow / GPU_CAP, { style: { fg: C.blue } });
	statCard(frame, cards[2], "experiments", `${S.experiments}`, `${Object.keys(S.byGpu).length ? "on " + Object.keys(S.byGpu).map(gpuKey).join(", ") : "none yet"}`);
	statCard(frame, cards[3], "verifier passes", `${S.passes} / ${S.verdicts}`, `${S.promotions.length} new bests`);
	const delivered = ags.filter((a) => a.submitted).length;
	statCard(frame, cards[4], "submitted", `${S.submitted} / ${ags.length} agents`, `${delivered} agent${delivered === 1 ? "" : "s"} delivered`);
	const billed = S.billing;
	const spentTotal = billed ? billed.total : S.spent;
	const spendCap = billed?.cap || SPEND_CAP;
	const spendSub = S.killswitch ? "KILLSWITCH ON"
		: billed ? Object.entries(billed.by_item).filter(([, v]) => v >= 0.01).slice(0, 2).map(([k, v]) => `${k.replace(/^(ep-)?zerosearch-/, "")} ${fmtMoney(v)}`).join(" · ") + ` · GPU est. ${fmtMoney(S.spent)}`
		: `${Math.min(100, (spentTotal / spendCap) * 100).toFixed(0)}% of cap · GPU experiments (est.)`;
	statCard(frame, cards[5], billed ? "spent (modal billing)" : "spent", `${fmtMoney(spentTotal)} / $${spendCap}`, spendSub, S.killswitch ? { fg: C.red, bold: true } : { fg: C.muted });
	if (cards[5].rows > 4) drawMeter(frame, { x: cards[5].x + 1, y: cards[5].y + 4, columns: cards[5].columns - 2, rows: 1 }, Math.min(1, spentTotal / spendCap), { style: { fg: spentTotal > spendCap * 0.8 ? C.red : C.green } });

	const [left, right] = split(bodyRect, "columns", [-1, -1], 1);

	// left: activity feed
	const feedInner = panel(frame, left, `activity · last ${Math.min(ACTIVITY_LIMIT, S.events.length)} of ${S.events.length} events`);
	const lines = activityLines(S);
	state.scroll = scrollList(frame, feedInner, lines, clampScroll(state.scroll, lines.length, feedInner.rows));

	// right: champion + attention + findings
	const attention = S.attention
		.filter((e) => Date.now() - Date.parse(e.t) < ATTENTION_WINDOW_MS)
		.sort((a, b) => b.t.localeCompare(a.t));
	const attnRows = attention.length ? Math.min(8, 2 + attention.length * 2) : 0;
	const [champRect, attnRect, findRect, streamRect] = split(right, "rows", [6, attnRows, 13, -1], 1);

	const champ = S.champion ? S.agents.get(S.champion) : null;
	const champInner = panel(frame, champRect, "best result so far", { fg: C.amber, bold: true });
	text(frame, champInner.x, champInner.y, champ ? `♛ ${champ.id}` : "—", { fg: C.amber, bold: true });
	if (champ) {
		text(frame, champInner.x, champInner.y + 1, champ.idea?.title || "waiting for the first verified result", { fg: C.slate });
		text(frame, champInner.x, champInner.y + 2, `${champ.wins} matchups won · ${champ.passes} passes · ${fmtMoney(champ.spent)} spent`, { fg: C.muted });
		if (champInner.rows > 4) text(frame, champInner.x, champInner.y + 3, `skills: ${champ.skills.join(", ") || "none"}`, { fg: C.violet });
		if (champInner.rows > 5) text(frame, champInner.x, champInner.y + 4, `${champ.mode}${champ.parents.length ? " of " + champ.parents.map(shortId).join(" × ") : ""} · island ${champ.island}`, { fg: C.muted });
	} else {
		text(frame, champInner.x, champInner.y + 1, "waiting for the first verified result", { fg: C.muted });
	}

	if (attnRows && attnRect.rows > 0) {
		const attnInner = panel(frame, attnRect, `attention · ${attention.length}`, { fg: attention.some((e) => e.payload?.severity === "critical") ? C.red : C.amber, bold: true });
		let row = attnInner.y;
		for (const e of attention) {
			if (row >= attnInner.y + attnInner.rows) break;
			const p = e.payload || {};
			const crit = p.severity === "critical";
			text(frame, attnInner.x, row, `${crit ? "CRITICAL" : "warning"} · ${p.source || "System"} · ${ago(e.t, S.now)}`, { fg: crit ? C.red : C.amber, bold: crit });
			if (row + 1 < attnInner.y + attnInner.rows) text(frame, attnInner.x, row + 1, `  ${p.message || "attention required"}${p.fix ? ` — fix: ${p.fix}` : ""}`, { fg: crit ? C.red : C.amber, dim: true });
			row += 2;
		}
	}

	const good = S.findings.filter((f) => f.type !== "fail");
	const findInner = panel(frame, findRect, `findings · ${good.length}`);
	let row = findInner.y;
	for (const f of good) {
		if (row >= findInner.y + findInner.rows) break;
		const label = f.type === "promoted" ? "BEST" : f.type === "pass" ? "PASS" : "FIND";
		const st = f.type === "promoted" ? { fg: C.amber, bold: true } : f.type === "pass" ? { fg: C.green } : { fg: C.violet };
		text(frame, findInner.x, row, `${label} ${shortId(f.agent)} · ${ago(f.t, S.now)}`, st);
		if (row + 1 < findInner.y + findInner.rows) text(frame, findInner.x, row + 1, truncate(`  ${f.title}`, findInner.columns), { fg: C.slate });
		row += 2;
	}
	if (!good.length) text(frame, findInner.x, row, "no findings yet", { fg: C.muted });

	// stream: one live line per agent — its latest event, freshest first
	const streamInner = panel(frame, streamRect, `stream · per-agent live`);
	const live = [...S.agents.values()]
		.filter((a) => a.lastEv)
		.sort((x, y) => (y.lastEv!.t || "").localeCompare(x.lastEv!.t || ""));
	row = streamInner.y;
	for (const a of live.slice(0, streamInner.rows)) {
		const e = a.lastEv!;
		const ageS = Math.max(0, (Date.now() - Date.parse(e.t)) / 1000);
		const [what] = describe(e);
		const act = (String(e.payload?.activity || "").replace(/\s+/g, " ").trim() || what).replaceAll(a.id, shortId(a.id));
		const gpu = a.activeGpu ? `on ${gpuKey(a.activeGpu)} ` : "";
		const st: StyleInput = a.id === S.champion ? { fg: C.amber }
			: a.status === "killed" ? { fg: C.red, dim: true }
			: a.status === "finished" ? { fg: C.green, dim: true }
			: ageS < 90 ? { fg: C.green }
			: ageS < 300 ? { fg: C.slate }
			: { fg: C.muted, dim: true };
		text(frame, streamInner.x, row, truncate(`${ago(e.t, S.now).padEnd(8)} ${shortId(a.id).padEnd(10)} ${gpu}${e.kind}: ${act}`, streamInner.columns), st);
		row++;
	}
	if (!live.length) text(frame, streamInner.x, row, "no agent activity yet", { fg: C.muted });
}
