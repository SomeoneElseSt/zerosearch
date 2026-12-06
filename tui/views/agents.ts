// Agents: table of all agents (id, island, gen, model, skills, status, spent,
// last activity); the highlighted agent's live rpc.jsonl transcript tails below.
import { split, text, truncate, type Frame, type Key, type Rect, type StyleInput } from "tui";
import type { Agent, Derived } from "../derive.ts";
import { ago, describe, fmtMoney, gpuKey, shortId } from "../format.ts";
import { C, L, panel, scrollList, clampScroll, type Line } from "../draw.ts";

const AGENT_CAP = 30;

export const state = { sel: 0, scroll: 0 };

function shortModel(m: string | null | undefined) {
	if (!m) return "—";
	return m.replace(/^.*--ep-zerosearch-/, "").replace(/\..*$/, "").replace(/-server$/, "") || m;
}

interface Row {
	id: string;
	main: boolean;
	agent: Agent | null;
}

function rows(S: Derived): Row[] {
	const ags = [...S.agents.values()].sort((a, b) => (a.status === "running" ? -1 : 1) - (b.status === "running" ? -1 : 1) || a.id.localeCompare(b.id));
	return [{ id: "__main", main: true, agent: null }, ...ags.map((agent) => ({ id: agent.id, main: false, agent }))];
}

export function selectedId(S: Derived) {
	const list = rows(S);
	return list[Math.max(0, Math.min(state.sel, list.length - 1))]?.id ?? "__main";
}

export function handleKey(key: Key, rowsInView: number, total: number) {
	if (key.name === "up" || key.text === "k") state.sel -= 1;
	else if (key.name === "down" || key.text === "j") state.sel += 1;
	else if (key.name === "pageup") state.sel -= rowsInView;
	else if (key.name === "pagedown") state.sel += rowsInView;
	else if (key.name === "home") state.sel = 0;
	else if (key.name === "end") state.sel = total - 1;
	else return false;
	state.sel = Math.max(0, Math.min(total - 1, state.sel));
	return true;
}

function rowLine(r: Row, S: Derived): Line {
	if (r.main) {
		const s = [
			" ◆ main".padEnd(13), "-".padEnd(3), "-".padEnd(3), "main".padEnd(9),
			"".padEnd(6), "".padEnd(6), "".padEnd(5), "orchestrator".padEnd(14),
			"".padEnd(20), `${S.main.length} decisions`,
		].join(" ");
		return L(s, { fg: C.violet });
	}
	const a = r.agent!;
	const last = a.lastEv ? describe(a.lastEv)[0] : "—";
	const idle = a.lastEv ? ago(a.lastEv.t, S.now) : "";
	const s = [
		` ${a.id === S.champion ? "♛" : " "} ${shortId(a.id)}`.padEnd(13),
		String(a.island).padEnd(3),
		String(a.gen).padEnd(3),
		a.status.padEnd(9),
		fmtMoney(a.spent).padStart(6),
		`/${AGENT_CAP}`.padEnd(6),
		(a.activeGpu ? gpuKey(a.activeGpu) : "").padEnd(5),
		truncate(shortModel(a.provider), 14).padEnd(14),
		truncate(a.skills.join(",") || "—", 20).padEnd(20),
		truncate(`${idle} ${last}`, 60),
	].join(" ");
	return L(s);
}

function transcriptLines(items: { cls: string; tag: string; text: string }[]): Line[] {
	const st: Record<string, StyleInput> = {
		cmd: { fg: C.violet }, sys: { fg: C.muted }, asst: { fg: C.slate }, usr: { fg: C.blue },
		tool: { fg: C.amber }, res: { fg: C.muted, dim: true }, turn: { fg: C.line },
	};
	return items.map((i) => L(i.tag ? `${i.tag}  ${i.text}` : i.text, st[i.cls] ?? { fg: C.slate }));
}

export function draw(frame: Frame, rect: Rect, S: Derived, tail: { items: { cls: string; tag: string; text: string }[]; state: string }) {
	const list = rows(S);
	state.sel = Math.max(0, Math.min(list.length - 1, state.sel));
	const tailRows = Math.max(4, Math.min(Math.floor(rect.rows * 0.45), rect.rows - 8));
	const [tableRect, tailRect] = split(rect, "rows", [-1, tailRows], 1);

	const tableInner = panel(frame, tableRect, `agents · ${list.length - 1} + orchestrator`);
	const header = [
		"   id".padEnd(13), "i".padEnd(3), "g".padEnd(3), "status".padEnd(9),
		"spent".padStart(6), "/cap".padEnd(6), "gpu".padEnd(5), "model".padEnd(14),
		"skills".padEnd(20), "last activity",
	].join(" ");
	text(frame, tableInner.x, tableInner.y, truncate(header, tableInner.columns), { fg: C.muted, underline: true });
	const body: Rect = { x: tableInner.x, y: tableInner.y + 1, columns: tableInner.columns, rows: tableInner.rows - 1 };
	const lines = list.map((r, i) => {
		const line = rowLine(r, S);
		if (i === state.sel) return L(line.s, { inverse: true });
		if (r.main) return line;
		const a = r.agent!;
		if (a.id === S.champion) return L(line.s, { fg: C.amber });
		if (a.status === "killed") return L(line.s, { fg: C.red, dim: true });
		if (a.status === "finished") return L(line.s, { fg: C.green, dim: true });
		return line;
	});
	if (state.sel < state.scroll) state.scroll = state.sel;
	if (state.sel >= state.scroll + body.rows) state.scroll = state.sel - body.rows + 1;
	state.scroll = scrollList(frame, body, lines, clampScroll(state.scroll, lines.length, body.rows));

	const sel = list[state.sel];
	const tailTitle = sel.main ? `main agent · ${S.main.length} decisions` : `${sel.id} · session/rpc.jsonl`;
	const tailInner = panel(frame, tailRect, tailTitle, { fg: C.blue, bold: true });
	let tailLines: Line[];
	if (sel.main) {
		tailLines = S.main.slice().reverse().slice(0, 200).map((e) => {
			const [what, detail] = describe(e);
			return L(`${ago(e.t, S.now).padEnd(8)} ${what}${detail ? "  ·  " + detail : ""}`, { fg: C.slate });
		});
	} else if (tail.state === "error") {
		tailLines = [L("transcript unavailable", { fg: C.red })];
	} else if (!tail.items.length) {
		tailLines = [L(tail.state === "loading" ? "loading transcript…" : "no transcript yet", { fg: C.muted })];
	} else {
		tailLines = transcriptLines(tail.items);
	}
	// stick to the newest entries (like a tail -f)
	scrollList(frame, tailInner, tailLines, Math.max(0, tailLines.length - tailInner.rows));
}
