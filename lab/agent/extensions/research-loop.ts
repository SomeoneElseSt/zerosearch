/**
 * research-loop - keeps the agent on the research loop.
 *
 * On session start, and after any bash call whose command contains `zs loop`, this reads
 * the agent's loop state from the hub (`GET /loop/<agent_id>`) plus the loop definition
 * (`GET /loop`, cached). When the current step changes it injects that step's instructions
 * and the text of its attached skills as a message, and it draws a one-line checklist in
 * the footer.
 *
 * It decides NOTHING: the hub judges every entry, this only echoes the hub's state.
 * The hub is unreachable in plenty of sessions, so failures are one log line, never fatal.
 */

import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { isBashToolResult } from "@earendil-works/pi-coding-agent";
import { registerFooterSection, requestFooterRender } from "./footer-host.ts";

const CONFIG_PATH = process.env.ZSLAB_CONFIG ?? "/opt/zslab/config.json";
const REQUEST_TIMEOUT_MS = 5000;
const LOOP_DIR = process.env.ZSLAB_LOOP_DIR ?? "/opt/zslab/loop";
/** Lines of a step's instructions repeated back after a failed entry. */
const INSTRUCTION_EXCERPT_LINES = 5;
/** `zs loop done <step>` - the entry is judged by the hub, not here. */
const LOOP_DONE_COMMAND = /\bzs\s+loop\s+done\s+([A-Za-z0-9_]+)/;
const EXPERIMENT_COMMAND = /\bzs\s+experiment\s+run\b/;
/** The gateway prints its machine-readable result on a final line with this prefix. */
const ZS_RESULT_PREFIX = "ZS_RESULT ";

/** Short names in the footer checklist; longer ids are used as they are. */
const SHORT_LABELS: Record<string, string> = {
	orient: "orient",
	hypothesis: "hyp",
	research: "research",
	look: "look",
	check_x: "x",
	diverge: "diverge",
	data: "data",
	reflect: "reflect",
};

interface LabConfig {
	hub_url: string;
	agent_id: string;
	role?: string;
}

interface StepOverride {
	instructions?: string;
}

interface StepDef {
	id: string;
	title?: string;
	instructions?: string;
	skills?: string[];
	role_overrides?: Record<string, StepOverride>;
}

interface LoopDef {
	steps?: StepDef[];
}

interface LoopLogEntry {
	step?: string;
	ok?: boolean;
	failed?: unknown;
}

interface AgentLoopState {
	cycle?: number;
	steps_done?: string[];
	current_step?: string | null;
	log?: LoopLogEntry[];
}

let config: LabConfig | undefined;
let loopDef: LoopDef | undefined;
let agentState: AgentLoopState | undefined;
/** "cycle:step" of the last injection, so a step is announced once per cycle. */
let lastInjectedKey: string | undefined;
let refreshing = false;
let unregisterFooter: (() => void) | undefined;
let lastLoggedProblem: string | undefined;

/** Log a problem once per distinct message instead of on every poll. */
function logProblem(message: string): void {
	if (message === lastLoggedProblem) return;
	lastLoggedProblem = message;
	console.error(`research-loop: ${message}`);
}

function readConfig(): LabConfig | undefined {
	if (config !== undefined) return config;
	if (!fs.existsSync(CONFIG_PATH)) {
		logProblem(`no config at ${CONFIG_PATH}`);
		return undefined;
	}
	let parsed: LabConfig;
	try {
		parsed = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf-8")) as LabConfig;
	} catch {
		logProblem(`config at ${CONFIG_PATH} is not valid JSON`);
		return undefined;
	}
	if (!parsed.hub_url || !parsed.agent_id) {
		logProblem(`config at ${CONFIG_PATH} is missing hub_url or agent_id`);
		return undefined;
	}
	config = parsed;
	return config;
}

/** GET a JSON document; undefined on any network or HTTP failure (never throws). */
async function getJson<T>(url: string, token: string): Promise<T | undefined> {
	const response = await fetch(url, {
		headers: { "X-Zerosearch-Token": token },
		signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
	}).catch(() => undefined);
	if (response === undefined || !response.ok) return undefined;
	return (await response.json().catch(() => undefined)) as T | undefined;
}

/** Drop a skill's YAML frontmatter; the body is what gets injected. */
function stripFrontmatter(text: string): string {
	if (!text.startsWith("---")) return text;
	const end = text.indexOf("\n---", 3);
	if (end < 0) return text;
	const after = text.indexOf("\n", end + 4);
	return after < 0 ? "" : text.slice(after + 1);
}

/** The step's instructions, with a director override applied when there is one. */
function stepInstructions(step: StepDef): string {
	const role = readConfig()?.role ?? "";
	return (step.role_overrides?.[role]?.instructions ?? step.instructions ?? "").trim();
}

/** Join the text blocks of a tool result; images are ignored. */
function textOf(content: ReadonlyArray<{ type: string; text?: string }>): string {
	const parts: string[] = [];
	for (const block of content) {
		if (block.type === "text" && typeof block.text === "string") parts.push(block.text);
	}
	return parts.join("\n");
}

function tryParseObject(text: string): Record<string, unknown> | undefined {
	try {
		const value: unknown = JSON.parse(text);
		if (typeof value !== "object" || value === null || Array.isArray(value)) return undefined;
		return value as Record<string, unknown>;
	} catch {
		return undefined;
	}
}

/** Find the JSON object on a `ZS_RESULT {json}` line; human text is never parsed. */
function parseZsResult(text: string): Record<string, unknown> | undefined {
	const lines = text.split(/\r?\n/);
	for (let index = lines.length - 1; index >= 0; index--) {
		const line = lines[index].trim();
		if (!line.startsWith(ZS_RESULT_PREFIX)) continue;
		return tryParseObject(line.slice(ZS_RESULT_PREFIX.length).trim());
	}
	return undefined;
}

/** Failed criteria as question text; entries may be strings or {name, question}. */
function failedQuestions(value: unknown): string[] {
	if (!Array.isArray(value)) return [];
	const questions: string[] = [];
	for (const item of value) {
		if (typeof item === "string") {
			questions.push(item);
			continue;
		}
		if (typeof item !== "object" || item === null) continue;
		const record = item as Record<string, unknown>;
		const question = record.question ?? record.name ?? record.criterion;
		if (typeof question === "string") questions.push(question);
	}
	return questions;
}

/** The first few non-empty lines of a step's instructions. */
function excerpt(text: string): string {
	return text
		.split(/\r?\n/)
		.filter((line) => line.trim())
		.slice(0, INSTRUCTION_EXCERPT_LINES)
		.join("\n");
}

function stepTitle(stepId: string): string {
	const step = loopDef?.steps?.find((candidate) => candidate.id === stepId);
	return step?.title ?? stepId;
}

function inject(pi: ExtensionAPI, message: string): void {
	pi.sendMessage(
		{ customType: "research-loop-feedback", content: message, display: true },
		{ deliverAs: "steer" },
	);
}

/** The newest notebook entry for a step; the hub appends them in order. */
function newestEntryForStep(state: AgentLoopState, stepId: string): LoopLogEntry | undefined {
	const log = state.log ?? [];
	for (let index = log.length - 1; index >= 0; index--) {
		if (log[index].step === stepId) return log[index];
	}
	return undefined;
}

/** A rejected `zs loop done`: name the failed criteria and repeat the step's instructions. */
function injectLoopDoneFeedback(pi: ExtensionAPI, stepId: string, state: AgentLoopState): void {
	const entry = newestEntryForStep(state, stepId);
	if (entry === undefined || entry.ok !== false) return;
	const failed = failedQuestions(entry.failed);
	if (failed.length === 0) return;
	const step = loopDef?.steps?.find((candidate) => candidate.id === stepId);
	const lines = [`You have not sufficiently done ${stepTitle(stepId)}. Missing:`, ...failed, "Redo it:"];
	const instructions = step === undefined ? "" : excerpt(stepInstructions(step));
	if (instructions) lines.push(instructions);
	inject(pi, lines.join("\n"));
}

/** A refused experiment: the loop gate says which steps are missing. */
function injectGateFeedback(pi: ExtensionAPI, command: string, output: string): void {
	if (!EXPERIMENT_COMMAND.test(command)) return;
	const parsed = parseZsResult(output);
	if (parsed === undefined || parsed.status !== "loop_gate") return;
	const steps = new Set<string>();
	if (Array.isArray(parsed.missing)) {
		for (const item of parsed.missing) {
			if (typeof item !== "object" || item === null) continue;
			const record = item as Record<string, unknown>;
			if (typeof record.step === "string") steps.add(stepTitle(record.step));
		}
	}
	const reason = typeof parsed.reason === "string" && parsed.reason.trim() ? parsed.reason.trim() : undefined;
	const subject = steps.size > 0 ? [...steps].join(", ") : (reason ?? "the loop gate is not satisfied");
	inject(pi, `Experiment refused: you have not sufficiently done ${subject}. Do those first.`);
}

/** The first skills directory that has this skill, searched in a fixed order. */
function readSkill(name: string): string | undefined {
	const here = path.dirname(fileURLToPath(import.meta.url));
	const dirs = [
		path.join(LOOP_DIR, "skills"),
		path.resolve(here, "../../loop/skills"),
		path.resolve(process.cwd(), "lab/loop/skills"),
	];
	for (const dir of dirs) {
		const file = path.join(dir, name, "SKILL.md");
		if (!fs.existsSync(file)) continue;
		return stripFrontmatter(fs.readFileSync(file, "utf-8"));
	}
	return undefined;
}

function buildInjection(step: StepDef, state: AgentLoopState): string {
	const instructions = stepInstructions(step);
	const parts = [`[research loop] cycle ${state.cycle ?? 1} - step: ${step.id}`];
	if (instructions) parts.push(instructions);
	for (const name of step.skills ?? []) {
		const body = readSkill(name);
		if (body !== undefined && body.trim()) parts.push(`Skill: ${name}\n\n${body.trim()}`);
	}
	parts.push(`When this step is done, run: zs loop done ${step.id} "<your entry>"`);
	return parts.join("\n\n");
}

function footerLine(): string | undefined {
	const state = agentState;
	const loop = loopDef;
	if (state === undefined || loop?.steps === undefined) return undefined;
	const done = new Set(state.steps_done ?? []);
	const marks = loop.steps.map((step) => `${done.has(step.id) ? "✓" : "·"}${SHORT_LABELS[step.id] ?? step.id}`);
	return `cycle ${state.cycle ?? 1}  ${marks.join(" ")}`;
}

async function refresh(pi: ExtensionAPI): Promise<AgentLoopState | undefined> {
	if (refreshing) return undefined;
	const cfg = readConfig();
	if (cfg === undefined) return undefined;
	refreshing = true;
	const hubUrl = cfg.hub_url.replace(/\/+$/, "");
	const token = process.env.ZEROSEARCH_TOKEN ?? "";
	const state = await getJson<AgentLoopState>(`${hubUrl}/loop/${encodeURIComponent(cfg.agent_id)}`, token);
	if (state === undefined) {
		refreshing = false;
		logProblem(`hub unreachable at ${hubUrl}`);
		return undefined;
	}
	lastLoggedProblem = undefined;
	agentState = state;
	if (loopDef === undefined) loopDef = await getJson<LoopDef>(`${hubUrl}/loop`, token);
	requestFooterRender();
	refreshing = false;

	const step = loopDef?.steps?.find((candidate) => candidate.id === state.current_step);
	if (step === undefined) return state;
	const key = `${state.cycle ?? 0}:${step.id}`;
	if (key === lastInjectedKey) return state;
	lastInjectedKey = key;
	pi.sendMessage(
		{
			customType: "research-loop",
			content: buildInjection(step, state),
			display: true,
		},
		{ deliverAs: "steer" },
	);
	return state;
}

export default function (pi: ExtensionAPI) {
	pi.on("session_start", (_event, _ctx) => {
		unregisterFooter?.();
		unregisterFooter = registerFooterSection({
			id: "research-loop",
			order: 10,
			attachTo: "last",
			placement: "after",
			render: (env) => {
				const line = footerLine();
				return line === undefined ? undefined : env.theme.fg("dim", line);
			},
		});
		void refresh(pi);
	});

	pi.on("tool_result", async (event, _ctx) => {
		if (!isBashToolResult(event)) return;
		const command = typeof event.input.command === "string" ? event.input.command : "";
		const output = textOf(event.content);
		if (command.includes("zs loop")) {
			const state = await refresh(pi);
			const match = LOOP_DONE_COMMAND.exec(command);
			if (state !== undefined && match !== null) injectLoopDoneFeedback(pi, match[1], state);
		}
		injectGateFeedback(pi, command, output);
	});

	pi.on("session_shutdown", () => {
		unregisterFooter?.();
		unregisterFooter = undefined;
	});
}
