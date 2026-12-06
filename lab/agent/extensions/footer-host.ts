/**
 * footer-host — the single owner of Pi's custom footer.
 *
 * Only this extension calls `ctx.ui.setFooter()`. Anything else that wants a
 * piece of the footer registers a section here instead, so adding an indicator
 * never means fighting another extension for the footer. Two extensions that
 * both call `setFooter` silently clobber each other, and whichever loads last
 * wins — that is the bug this removes.
 *
 * The footer itself reproduces the built-in one (path with git branch, token
 * stats, context gauge, extension statuses) minus the model string on the right:
 * the model id, thinking level and provider prefix are never drawn. The model is
 * untouched — this is display only.
 *
 * Sections are ordered by `order`, then by id for stability. A section renders
 * either whole lines, or — with `attachTo` — a fragment joined to the first or last
 * line, which is how a small count can sit beside other stats. `placement` decides
 * where on that line: "end" right-aligns it against the terminal edge, "after" puts
 * it directly after the line's own text.
 *
 * The registry lives on `globalThis`, not in this module's scope: extensions are
 * loaded as separate modules, and a shared global guarantees one registry even
 * if two extensions somehow resolve this file to different module instances.
 */

import type {
	ContextUsage,
	ExtensionAPI,
	ExtensionContext,
	ReadonlyFooterDataProvider,
	SessionEntry,
} from "@earendil-works/pi-coding-agent";
import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import { isAbsolute, relative, resolve, sep } from "node:path";

/** Everything a section needs to draw itself. */
export interface FooterEnv {
	ctx: ExtensionContext;
	theme: any;
	footerData: ReadonlyFooterDataProvider;
	width: number;
}

export interface FooterSection {
	/** Unique key; registering the same id twice replaces the earlier section. */
	id: string;
	/** Lower numbers render first. */
	order: number;
	/** Which footer line an inline fragment joins; defaults to the last one. */
	attachTo?: "first" | "last";
	/** Where on that line: "end" right-aligns against the edge, "after" follows the text. Defaults to "end". */
	placement?: "end" | "after";
	/** Return undefined to render nothing this frame. */
	render(env: FooterEnv): string | string[] | undefined;
}

interface FooterHost {
	sections: Map<string, FooterSection>;
	/** Set while a footer is installed; lets sections ask for a repaint. */
	requestRender?: () => void;
}

const HOST_KEY = "__piFooterHost";

/** Separator drawn between a line's own text and an "after" fragment. */
const INLINE_SEPARATOR = "·";

/** The one registry for this process, created on first use. */
export function getFooterHost(): FooterHost {
	const scope = globalThis as unknown as Record<string, FooterHost | undefined>;
	const existing = scope[HOST_KEY];
	if (existing !== undefined) return existing;
	const host: FooterHost = { sections: new Map() };
	scope[HOST_KEY] = host;
	return host;
}

/** Register a section. Returns a function that removes it again. */
export function registerFooterSection(section: FooterSection): () => void {
	const host = getFooterHost();
	host.sections.set(section.id, section);
	requestFooterRender();
	return () => {
		host.sections.delete(section.id);
		requestFooterRender();
	};
}

/** Repaint the footer, if one is installed. Safe to call at any time. */
export function requestFooterRender(): void {
	getFooterHost().requestRender?.();
}

function orderedSections(): FooterSection[] {
	return [...getFooterHost().sections.values()].sort(
		(first, second) => first.order - second.order || first.id.localeCompare(second.id),
	);
}

/** Auto-compaction state for the context gauge's "(auto)" marker, refreshed on session start. */

/** Token counts, compacted the way the built-in footer does. */
function formatTokens(count: number): string {
	if (count < 1000) return count.toString();
	if (count < 10000) return `${(count / 1000).toFixed(1)}k`;
	if (count < 1000000) return `${Math.round(count / 1000)}k`;
	if (count < 10000000) return `${(count / 1000000).toFixed(1)}M`;
	return `${Math.round(count / 1000000)}M`;
}

/** The cwd with the home directory collapsed to `~`, as the built-in footer shows it. */
function formatCwdForFooter(cwd: string, home: string | undefined): string {
	if (!home) return cwd;
	const resolvedCwd = resolve(cwd);
	const relativeToHome = relative(resolve(home), resolvedCwd);
	const insideHome =
		relativeToHome === "" ||
		(relativeToHome !== ".." && !relativeToHome.startsWith(`..${sep}`) && !isAbsolute(relativeToHome));
	if (!insideHome) return cwd;
	return relativeToHome === "" ? "~" : `~${sep}${relativeToHome}`;
}

interface UsageTotals {
	input: number;
	output: number;
	cacheRead: number;
	cacheWrite: number;
	cost: number;
}

interface SessionStats {
	usageTotals: UsageTotals;
	latestCacheHitRate?: number;
	contextUsage?: ContextUsage;
}

/**
 * Usage totals and context usage scan the whole session, and the footer renders
 * on every frame. Entries are append-only and every append moves the leaf, so
 * the result only changes with the session, leaf, or entry count.
 */
const statsCache = new Map<string, SessionStats & { leafId: string | null; entryCount: number }>();

function addUsage(totals: UsageTotals, usage: { input: number; output: number; cacheRead: number; cacheWrite: number; cost: { total: number } }): void {
	totals.input += usage.input;
	totals.output += usage.output;
	totals.cacheRead += usage.cacheRead;
	totals.cacheWrite += usage.cacheWrite;
	totals.cost += usage.cost.total;
}

/** Cumulative usage from every entry in the session, not just post-compaction messages. */
function sumSessionUsage(entries: readonly SessionEntry[]): { totals: UsageTotals; latestCacheHitRate?: number } {
	const totals: UsageTotals = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0 };
	let latestCacheHitRate: number | undefined;
	for (const entry of entries) {
		if (entry.type === "usage") {
			addUsage(totals, entry.usage);
			continue;
		}
		if ((entry.type === "branch_summary" || entry.type === "compaction") && entry.usage) {
			addUsage(totals, entry.usage);
			continue;
		}
		if (entry.type !== "message") continue;
		if (entry.message.role === "toolResult") {
			if (entry.message.usage) addUsage(totals, entry.message.usage);
			continue;
		}
		if (entry.message.role !== "assistant") continue;
		addUsage(totals, entry.message.usage);
		const promptTokens = entry.message.usage.input + entry.message.usage.cacheRead + entry.message.usage.cacheWrite;
		latestCacheHitRate = promptTokens > 0 ? (entry.message.usage.cacheRead / promptTokens) * 100 : undefined;
	}
	return { totals, latestCacheHitRate };
}

function readSessionStats(ctx: ExtensionContext): SessionStats {
	const sessionManager = ctx.sessionManager;
	const sessionId = sessionManager.getSessionId();
	const leafId = sessionManager.getLeafId();
	const entryCount = sessionManager.getEntries().length;
	const cached = statsCache.get(sessionId);
	if (cached !== undefined && cached.leafId === leafId && cached.entryCount === entryCount) {
		return { ...cached, contextUsage: ctx.getContextUsage() };
	}
	const { totals, latestCacheHitRate } = sumSessionUsage(sessionManager.getEntries());
	const stats = { usageTotals: totals, latestCacheHitRate, leafId, entryCount };
	statsCache.set(sessionId, stats);
	return { ...stats, contextUsage: ctx.getContextUsage() };
}

/** The path line: cwd, git branch, and session name. */
function pathLine(env: FooterEnv): string {
	let pwd = formatCwdForFooter(env.ctx.sessionManager.getCwd(), process.env.HOME || process.env.USERPROFILE);
	const branch = env.footerData.getGitBranch();
	if (branch) pwd = `${pwd} (${branch})`;
	const sessionName = env.ctx.sessionManager.getSessionName();
	if (sessionName) pwd = `${pwd} • ${sessionName}`;
	return env.theme.fg("dim", pwd);
}

/**
 * The context gauge, colored by pressure like the built-in footer.
 * Shows only the percentage: the model's max context is a constant the user
 * already knows, and it costs the widest columns on the line.
 */
function contextGauge(env: FooterEnv, stats: SessionStats): string {
	const percent = stats.contextUsage?.percent ?? null;
	// Labelled so it reads apart from the unlabelled ↑/↓/R/W totals beside it.
	const display = percent === null ? "CX?%" : `CX${percent.toFixed(1)}%`;
	if (percent !== null && percent > 90) return env.theme.fg("error", display);
	if (percent !== null && percent > 70) return env.theme.fg("warning", display);
	return env.theme.fg("dim", display);
}

/** The stats line: token counters, cache hit rate, cost, then the context gauge. */
function statsLine(env: FooterEnv): string {
	const stats = readSessionStats(env.ctx);
	const { usageTotals, latestCacheHitRate } = stats;
	const dim = (text: string) => env.theme.fg("dim", text);
	const parts: string[] = [];
	if (usageTotals.input) parts.push(dim(`↑${formatTokens(usageTotals.input)}`));
	if (usageTotals.output) parts.push(dim(`↓${formatTokens(usageTotals.output)}`));
	if (usageTotals.cacheRead) parts.push(dim(`R${formatTokens(usageTotals.cacheRead)}`));
	if (usageTotals.cacheWrite) parts.push(dim(`W${formatTokens(usageTotals.cacheWrite)}`));
	if ((usageTotals.cacheRead > 0 || usageTotals.cacheWrite > 0) && latestCacheHitRate !== undefined) {
		parts.push(dim(`CH${latestCacheHitRate.toFixed(1)}%`));
	}
	parts.push(contextGauge(env, stats));
	if (usageTotals.cost) parts.push(dim(`$${usageTotals.cost.toFixed(3)}`));
	return parts.join(" ");
}

/** Extension statuses set via ctx.ui.setStatus(), one line, sorted by key. */
function statusLines(env: FooterEnv): string[] {
	const statuses = env.footerData.getExtensionStatuses();
	if (statuses.size === 0) return [];
	const text = [...statuses.entries()]
		.sort(([first], [second]) => first.localeCompare(second))
		.map(([, value]) => value.replace(/[\r\n\t]/g, " ").replace(/ +/g, " ").trim())
		.join(" ");
	return [truncateToWidth(text, env.width, env.theme.fg("dim", "..."))];
}

/** What the footer shows before any registered section adds to it. */
function baseLines(env: FooterEnv): string[] {
	return [pathLine(env), statsLine(env), ...statusLines(env)];
}

/**
 * Append a fragment to a line, right-aligned.
 *
 * The fragment is dropped rather than allowed to eat the line it joins: a footer
 * line carries stats that must stay readable, so when the line plus the fragment
 * does not fit the terminal, the line is left exactly as drawn.
 */
function placeInlineFragment(lastLine: string, fragment: string, width: number): string {
	const fragmentWidth = visibleWidth(fragment);
	if (fragmentWidth === 0) return lastLine;
	const lineWidth = visibleWidth(lastLine);
	if (lineWidth + 1 + fragmentWidth > width) return lastLine;
	const pad = " ".repeat(Math.max(1, width - lineWidth - fragmentWidth));
	return `${lastLine}${pad}${fragment}`;
}

/**
 * Append a fragment directly after a line's own text, separated by a centered dot.
 *
 * Dropped rather than truncated when it does not fit, for the same reason as
 * placeInlineFragment: the line carries stats that must stay readable.
 */
function appendInlineFragment(line: string, fragment: string, width: number): string {
	const fragmentWidth = visibleWidth(fragment);
	if (fragmentWidth === 0) return line;
	// A line with nothing on it gets no leading separator.
	const separator = visibleWidth(line) === 0 ? "" : ` ${INLINE_SEPARATOR} `;
	if (visibleWidth(line) + separator.length + fragmentWidth > width) return line;
	return `${line}${separator}${fragment}`;
}

/** Place one fragment on its line according to its own placement. */
function placeFragment(line: string, fragment: PlacedFragment, width: number): string {
	if (fragment.placement === "after") return appendInlineFragment(line, fragment.text, width);
	return placeInlineFragment(line, fragment.text, width);
}

/** The attach target of every section, so shared lines are laid out once with their fragments reserved. */
interface PlacedFragment {
	text: string;
	placement: "end" | "after";
}

interface AttachPlan {
	/** Fragments reserved at the right end of the path line. */
	first: PlacedFragment[];
	/** Fragments reserved at the right end of the stats line and after it. */
	last: PlacedFragment[];
}

/** Columns a line must give up to make room for its right-aligned fragments. */
function reservedWidth(fragments: PlacedFragment[]): number {
	const atEnd = fragments.filter((fragment) => fragment.placement === "end").map((fragment) => fragment.text);
	if (atEnd.length === 0) return 0;
	return visibleWidth(atEnd.join(" ")) + 1;
}

/** A section's render result as a list of fragments; undefined renders nothing. */
function asFragments(output: string | string[] | undefined): string[] {
	if (output === undefined) return [];
	return Array.isArray(output) ? output : [output];
}

/** Space left on a base line once its own content is drawn. */
function attachRoom(width: number, line: string): number {
	return Math.max(0, width - visibleWidth(line) - 1);
}

/**
 * Render the footer: the built-in content (path, stats, statuses), then each
 * registered section — attached to an existing line, or as lines of its own.
 *
 * Attached sections render first, sized to the room their target line leaves, and
 * that width is reserved before the shared lines are laid out again — so a line
 * plus its fragment always fits the terminal instead of being truncated at the
 * right edge, and a fragment that still does not fit is dropped, never the line.
 */
function renderSections(env: FooterEnv): string[] {
	const fullBase = baseLines(env);
	const plan: AttachPlan = { first: [], last: [] };
	const ownLines: string[] = [];
	for (const section of orderedSections()) {
		if (section.attachTo === undefined) {
			ownLines.push(...asFragments(section.render(env)));
			continue;
		}
		const index = section.attachTo === "first" ? 0 : 1;
		const room = attachRoom(env.width, fullBase[index] ?? "");
		const placement = section.placement ?? "end";
		const fragments = asFragments(section.render({ ...env, width: room })).map((text) => ({ text, placement }));
		plan[section.attachTo].push(...fragments);
	}

	const reserved = Math.max(reservedWidth(plan.first), reservedWidth(plan.last));
	if (plan.first.length === 0 && plan.last.length === 0) return [...fullBase, ...ownLines];
	const lines = reserved === 0 ? [...fullBase] : baseLines({ ...env, width: Math.max(1, env.width - reserved) });
	lines.push(...ownLines);
	for (const fragment of plan.first) lines[0] = placeFragment(lines[0], fragment, env.width);
	for (const fragment of plan.last) lines[1] = placeFragment(lines[1], fragment, env.width);
	return lines;
}

function installFooter(ctx: ExtensionContext): void {
	if (!ctx.hasUI) return;
	ctx.ui.setFooter((tui, theme, footerData) => {
		const host = getFooterHost();
		host.requestRender = () => tui.requestRender();
		const unsubscribe = footerData.onBranchChange(() => tui.requestRender());
		return {
			dispose: () => {
				host.requestRender = undefined;
				unsubscribe();
			},
			invalidate() {},
			render(width: number): string[] {
				const lines = renderSections({ ctx, theme, footerData, width });
				if (lines.length === 0) return [theme.fg("dim", "")];
				return lines.map((line) => truncateToWidth(line, width, ""));
			},
		};
	});
}

export default function (pi: ExtensionAPI) {
	// Every session_start re-installs the footer, including reason "reload": /reload
	// runs resetExtensionUI(), which clears extension footers and remounts the
	// built-in one, and pi does not re-import extension modules, so nothing else
	// would ever put ours back. Without this, one /reload silently drops every
	// registered section until pi is restarted.
	pi.on("session_start", (_event, ctx) => {
		installFooter(ctx);
	});

	pi.on("session_shutdown", (event, ctx) => {
		// A reload tears the footer down and session_start puts it straight back;
		// only a real exit should clear the registry's render hook.
		if (event.reason === "reload") return;
		getFooterHost().requestRender = undefined;
		ctx.ui.setFooter(undefined);
	});
}
