// Shared drawing helpers: palette, boxed panels, scrollable styled text lists.
import { drawBox, text, truncate, type Frame, type Rect, type StyleInput } from "tui";

export const C = {
	green: "#6ce0b4",
	red: "#ffaaa8",
	amber: "#ffc66e",
	violet: "#cbb6ff",
	blue: "#a9c5ff",
	slate: "#c8d0df",
	muted: "#7d8698",
	line: "#414754",
	greenBg: "#17382e",
	redBg: "#482727",
	amberBg: "#44321e",
	violetBg: "#382a52",
	blueBg: "#213453",
} as const;

export type Line = { s: string; st?: StyleInput };

export const L = (s: string, st?: StyleInput): Line => ({ s, st });

// A panel with a rounded border and a title in its top edge; returns the inner rect.
export function panel(frame: Frame, rect: Rect, title: string, titleSt?: StyleInput) {
	return drawBox(frame.cells, rect, {
		border: "rounded",
		style: frame.styles.style({ fg: C.line }),
		title: ` ${title} `,
		titleStyle: frame.styles.style(titleSt ?? { fg: C.slate, bold: true }),
	});
}

// Draws `lines` into `rect` starting at `offset`, with a scrollbar track on the
// right edge when the content is taller than the view. Returns the offset used.
export function scrollList(frame: Frame, rect: Rect, lines: readonly Line[], offset: number) {
	const rows = Math.max(0, rect.rows);
	const most = Math.max(0, lines.length - rows);
	offset = Math.max(0, Math.min(most, offset));
	const wide = lines.length > rows && rect.columns > 3 ? rect.columns - 1 : rect.columns;
	for (let i = 0; i < rows && offset + i < lines.length; i++) {
		const line = lines[offset + i];
		text(frame, rect.x, rect.y + i, truncate(line.s, wide), line.st, { x: rect.x, y: rect.y, columns: wide, rows });
	}
	if (wide !== rect.columns) {
		const x = rect.x + rect.columns - 1;
		const thumb = Math.max(1, Math.round((rows * rows) / lines.length));
		const top = most ? Math.round(((rows - thumb) * offset) / most) : 0;
		for (let row = 0; row < rows; row++) {
			text(frame, x, rect.y + row, row >= top && row < top + thumb ? "┃" : "│", { fg: C.line });
		}
	}
	return offset;
}

export const clampScroll = (offset: number, total: number, rows: number) =>
	Math.max(0, Math.min(Math.max(0, total - rows), offset));

export function statusSt(status: string, champion = false): StyleInput {
	if (champion) return { fg: C.amber, bold: true };
	if (status === "running") return { fg: C.blue };
	if (status === "finished") return { fg: C.green };
	if (status === "killed") return { fg: C.red };
	return { fg: C.slate };
}

export function badge(type: string): [string, StyleInput] {
	switch (type) {
		case "promoted": return ["BEST", { fg: C.amber, bg: C.amberBg, bold: true }];
		case "pass": return ["PASS", { fg: C.green, bg: C.greenBg }];
		case "fail": return ["FAIL", { fg: C.red, bg: C.redBg }];
		case "finding": return ["FIND", { fg: C.violet, bg: C.violetBg }];
		case "selection": return ["PICK", { fg: C.blue, bg: C.blueBg }];
		default: return ["????", { fg: C.slate }];
	}
}
