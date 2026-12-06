// Findings: findings/verdicts/selection events feed, newest first.
import { split, text, type Frame, type Key, type Rect } from "tui";
import type { Derived, Finding } from "../derive.ts";
import { ago, describe, fmtTime, shortId } from "../format.ts";
import { C, L, badge, panel, scrollList, clampScroll, type Line } from "../draw.ts";

export const state = { scroll: 0, filter: "all" };

const FILTERS = ["all", "promoted", "pass", "finding", "fail", "selection"] as const;

export function handleKey(key: Key, rows: number, total: number) {
	if (key.name === "up" || key.text === "k") state.scroll -= 1;
	else if (key.name === "down" || key.text === "j") state.scroll += 1;
	else if (key.name === "pageup") state.scroll -= rows;
	else if (key.name === "pagedown") state.scroll += rows;
	else if (key.name === "home") state.scroll = 0;
	else if (key.name === "end") state.scroll = total;
	else if (key.name === "left" || key.name === "right") {
		const i = FILTERS.indexOf(state.filter as (typeof FILTERS)[number]);
		const step = key.name === "right" ? 1 : FILTERS.length - 1;
		state.filter = FILTERS[(Math.max(0, i) + step) % FILTERS.length];
		state.scroll = 0;
	} else return false;
	return true;
}

function feedItems(S: Derived): Finding[] {
	const selections: Finding[] = S.selections.map((e) => {
		const [what, detail] = describe(e);
		return { type: "selection", agent: e.payload?.picked_agent || "main", t: e.t, title: what, text: detail };
	});
	return [...S.findings, ...selections].sort((a, b) => new Date(b.t).getTime() - new Date(a.t).getTime());
}

export function draw(frame: Frame, rect: Rect, S: Derived) {
	const all = feedItems(S);
	const counts = Object.fromEntries(FILTERS.map((t) => [t, t === "all" ? all.length : all.filter((f) => f.type === t).length]));
	const rows = all.filter((f) => state.filter === "all" || f.type === state.filter);

	const [headRect, listRect] = split(rect, "rows", [3, -1], 1);
	let x = headRect.x;
	for (const t of FILTERS) {
		const label = { all: "all", promoted: "bests", pass: "passes", finding: "findings", fail: "rejected", selection: "picks" }[t];
		const on = state.filter === t;
		const s = ` ${label} ${counts[t]} `;
		text(frame, x, headRect.y + 1, s, on ? { inverse: true, bold: true } : { fg: C.muted });
		x += s.length + 1;
	}
	text(frame, headRect.x + headRect.columns - 24, headRect.y + 1, "←/→ filter", { fg: C.muted });

	const inner = panel(frame, listRect, `findings & efforts · ${rows.length} newest first`);
	const lines: Line[] = rows.map((f) => {
		const [lbl, st] = badge(f.type);
		return L(`${fmtTime(f.t)} ${lbl} ${shortId(f.agent).padEnd(10)} ${f.title}${f.text ? "  ·  " + f.text : ""} · ${ago(f.t, S.now)}`, st);
	});
	if (!lines.length) lines.push(L("nothing yet", { fg: C.muted }));
	state.scroll = scrollList(frame, inner, lines, clampScroll(state.scroll, lines.length, inner.rows));
}
