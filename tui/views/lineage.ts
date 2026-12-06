// Lineage: parent→child tree of agents as an indented tree with verdicts.
import { text, truncate, type Frame, type Key, type Rect } from "tui";
import type { Agent, Derived } from "../derive.ts";
import { ago, fmtMoney, shortId } from "../format.ts";
import { C, L, panel, scrollList, clampScroll, type Line } from "../draw.ts";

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

// Ancestor chain of the champion, following the best-rated parent (as championPath()).
function championPath(S: Derived) {
	const path = new Set<string>();
	let cur = S.champion;
	while (cur && !path.has(cur)) {
		path.add(cur);
		const a = S.agents.get(cur);
		if (!a || !a.parents.length) break;
		cur = a.parents.map((p) => S.agents.get(p)).filter((x): x is Agent => !!x)
			.sort((x, y) => (y.best ?? 0) - (x.best ?? 0))[0]?.id ?? null;
	}
	return path;
}

function nodeLines(a: Agent, S: Derived, depth: number, last: boolean, onPath: boolean): Line[] {
	const champ = a.id === S.champion;
	const connector = depth === 0 ? "" : last ? "└─ " : "├─ ";
	const mark = champ ? "♛ " : onPath ? "› " : "  ";
	const head =
		`${"  ".repeat(Math.max(0, depth - 1))}${connector}${mark}${shortId(a.id)} ` +
		`${a.status} · i${a.island} g${a.gen} · ${a.mode}${a.parents.length ? " of " + a.parents.map(shortId).join(" × ") : ""}`;
	const st = champ ? { fg: C.amber, bold: true } : a.status === "killed" ? { fg: C.red } : a.status === "finished" ? { fg: C.green } : { fg: C.slate };
	const lines = [L(head, st)];
	const verdict = a.verdicts[a.verdicts.length - 1];
	const stats = `${a.passes}✓ ${a.wins}w ${a.experiments.length}exp ${fmtMoney(a.spent)}${a.provider ? " · " + a.provider.replace(/^[^/]*--ep-zerosearch-/, "").replace(/-server\..*$/, "") : ""}`;
	const pad = "  ".repeat(depth) + "   ";
	lines.push(L(`${pad}${a.idea?.title || "forming a hypothesis…"}`, { fg: C.muted }));
	lines.push(L(`${pad}${stats}${verdict ? ` · last verdict ${verdict.pass ? "PASS" : "fail"} ${ago(verdict.t, S.now)}` : " · no verdicts"}${a.findings.length ? ` · ${a.findings.length} findings` : ""}`,
		verdict?.pass ? { fg: C.green, dim: true } : { fg: C.muted, dim: true }));
	return lines;
}

function buildLines(S: Derived): Line[] {
	const kids = new Map<string, Agent[]>();
	const roots: Agent[] = [];
	for (const a of S.agents.values()) {
		const known = a.parents.filter((p) => S.agents.has(p));
		if (!known.length) roots.push(a);
		for (const p of known) {
			if (!kids.has(p)) kids.set(p, []);
			kids.get(p)!.push(a);
		}
	}
	const bySpawn = (x: Agent, y: Agent) => (x.spawned || "").localeCompare(y.spawned || "");
	roots.sort(bySpawn);
	for (const k of kids.values()) k.sort(bySpawn);
	const onPath = championPath(S);
	const lines: Line[] = [];
	let lastGen = -1;
	// Unvisited agents (cycles or missing parents) get listed at the end so nothing is hidden.
	const seen = new Set<string>();
	const visitMark = (a: Agent, depth: number, last: boolean) => {
		if (seen.has(a.id)) return;
		seen.add(a.id);
		if (a.gen !== lastGen && depth === 0) {
			lastGen = a.gen;
			lines.push(L(`── generation ${a.gen}${a.gen === 0 ? " · seeds" : ""} ──`, { fg: C.line }));
		}
		lines.push(...nodeLines(a, S, depth, last, onPath.has(a.id)));
		const children = kids.get(a.id) || [];
		children.forEach((c, i) => visitMark(c, depth + 1, i === children.length - 1));
	};
	roots.forEach((r, i) => visitMark(r, 0, i === roots.length - 1));
	const orphans = [...S.agents.values()].filter((a) => !seen.has(a.id)).sort(bySpawn);
	if (orphans.length) {
		lines.push(L("── cycles / missing parents ──", { fg: C.line }));
		orphans.forEach((a, i) => visitMark(a, 0, i === orphans.length - 1));
	}
	return lines;
}

export function draw(frame: Frame, rect: Rect, S: Derived) {
	const lines = buildLines(S);
	const inner = panel(frame, rect, `lineage · ${S.agents.size} agents · ♛ best · › path to best`);
	if (!lines.length) {
		text(frame, inner.x, inner.y, "no agents yet", { fg: C.muted });
		return;
	}
	state.scroll = scrollList(frame, inner, lines, clampScroll(state.scroll, lines.length, inner.rows));
}
