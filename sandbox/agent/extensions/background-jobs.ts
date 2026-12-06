/**
 * Background jobs.
 *
 * `background_run` starts a command detached, returns a job ID immediately, and
 * injects a message back into the session when the job exits, which wakes the
 * agent. `background_status` reads the job table or one job's log tail.
 *
 * Job state lives in ~/.pi/agent/background-jobs/<id>/:
 *   cmd       the command, as given
 *   pid       process id of the wrapper shell
 *   log       combined stdout/stderr
 *   status    running | exited | stopped
 *   exit      exit code, written when the job ends
 *   owner     session id of the Pi session that started the job
 *   seen      written by background_status once the agent reads the result
 *
 * JOBS_DIR is shared by every Pi session on the machine, so each session only
 * announces and counts the jobs it owns. Without the owner file a job ending in
 * one session would wake every other session with an unrelated message.
 *
 * The footer is replaced so the "waiting on N background tasks" indicator sits
 * inline at the end of the stats line, in the same dim style as the token counts.
 *
 * startJob is also shared with background-bash.ts through globalThis: that
 * extension moves an already running bash command in here when the user presses
 * ctrl+b, so a moved command becomes an ordinary job of this table.
 */

import * as fs from "node:fs";
import * as path from "node:path";
import * as os from "node:os";
import { spawn } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { registerFooterSection, requestFooterRender } from "./footer-host.ts";

const JOBS_DIR = path.join(os.homedir(), ".pi", "agent", "background-jobs");
const SESSIONS_DIR = path.join(os.homedir(), ".pi", "agent", "sessions");
const POLL_INTERVAL_MS = 1000;
const LOG_TAIL_LINES = 40;
/**
 * Finished jobs are deleted once read, so nothing accumulates. Unread ones are
 * kept this long as a backstop, for jobs whose session died before reading them.
 * Pi keeps no job history outside these directories, so the log is the record.
 */
const JOB_RETENTION_MS = 72 * 60 * 60 * 1000;

let runningJobs = 0;
/** Job ids already announced, so an exit wakes a session once. */
const announced = new Set<string>();
/** Session id of the session this extension instance belongs to. */
let currentOwner: string | undefined;

/** The part of this extension that background-bash uses to move a running command in. */
interface BackgroundJobsBridge {
	createJob(command: string, cwd: string, owner: string): { id: string; log: string };
	adoptRunningJob(id: string, abort: () => void): void;
	finishJob(id: string, exitCode: number | null): void;
}

function jobDir(id: string): string {
	return path.join(JOBS_DIR, id);
}

function readIfExists(file: string): string | undefined {
	try {
		return fs.readFileSync(file, "utf-8").trim();
	} catch {
		return undefined;
	}
}

function isAlive(pid: number): boolean {
	try {
		process.kill(pid, 0);
		return true;
	} catch {
		return false;
	}
}

function tailLog(id: string, lines = LOG_TAIL_LINES): string {
	const logPath = path.join(jobDir(id), "log");
	const log = readIfExists(logPath);
	if (!log) return "(no output yet)";
	const all = log.split("\n");
	const tail = all.slice(-lines).join("\n");
	const omitted = all.length - lines;
	if (omitted <= 0) return tail;
	return `... ${omitted} earlier lines omitted ...\n${tail}`;
}

function listJobIds(): string[] {
	try {
		return fs.readdirSync(JOBS_DIR).sort();
	} catch {
		return [];
	}
}

function readOwner(id: string): string | undefined {
	return readIfExists(path.join(jobDir(id), "owner"));
}

/**
 * A job's real status. The wrapper writes "exited" itself, but if the process is
 * killed — or the machine sleeps through it — the file keeps saying "running"
 * forever. So a recorded pid that is no longer alive overrides the file: the job
 * is reported as stopped and the files are corrected once, so every later read
 * (and other sessions) sees the truth.
 */
function jobStatus(id: string): string {
	const recorded = readIfExists(path.join(jobDir(id), "status")) ?? "unknown";
	// "unknown" is a wrapper that died before writing a status file: it is judged by
	// its pid exactly like a running one, so it cannot report running forever.
	const unsettled = recorded === "running" || recorded === "unknown";
	// A job dir with no log yet is still starting up, not broken.
	if (unsettled && readIfExists(path.join(jobDir(id), "log")) === undefined) return "starting";
	if (!unsettled) return recorded;
	const pidText = readIfExists(path.join(jobDir(id), "pid"));
	if (pidText === undefined) return recorded;
	const pid = Number(pidText);
	if (!Number.isFinite(pid) || isAlive(pid)) return recorded;
	const dir = jobDir(id);
	fs.writeFileSync(path.join(dir, "status"), "stopped");
	if (readIfExists(path.join(dir, "exit")) === undefined) {
		fs.writeFileSync(path.join(dir, "exit"), "killed");
	}
	return "stopped";
}

/**
 * Whether the session that owns a job is still alive. Session files are
 * ~/.pi/agent/sessions/<encoded-cwd>/<timestamp>_<id>.jsonl — the id is a suffix,
 * not the whole filename — so match on the suffix. A job whose owner file is gone
 * is orphaned. An owner that cannot be checked is treated as alive, so a reaper
 * bug can never hide a job that is genuinely running.
 */
function ownerAlive(id: string): boolean {
	const owner = readOwner(id);
	if (owner === undefined) return true;
	try {
		for (const dir of fs.readdirSync(SESSIONS_DIR)) {
			const files = fs.readdirSync(path.join(SESSIONS_DIR, dir));
			if (files.some((file) => file === `${owner}.jsonl` || file.endsWith(`_${owner}.jsonl`))) return true;
		}
		return false;
	} catch {
		// Cannot check (missing dir, permissions): assume alive rather than reap a live job.
		return true;
	}
}

/** Label a job's status for a human read: orphans say so instead of looking alive. */
function statusLabel(id: string, status: string): string {
	if (status === "running" && !ownerAlive(id)) return "orphaned";
	return status;
}

/** Running jobs owned by this session; other sessions' jobs are not ours to report. */
function countRunning(owner: string | undefined): number {
	if (owner === undefined) return 0;
	// Only this session's jobs whose owner session is still live: a dead session's
	// leftovers must not read as "waiting on N background tasks".
	return listJobIds().filter((id) => readOwner(id) === owner && ownerAlive(id) && jobStatus(id) === "running").length;
}

/**
 * Delete finished, already-read jobs, plus anything finished and older than the
 * retention window. A running job is never touched, and neither is one that has
 * not been read yet within the window.
 */
function sweepFinishedJobs(): string[] {
	const removed: string[] = [];
	const now = Date.now();
	for (const id of listJobIds()) {
		const dir = jobDir(id);
		const status = jobStatus(id);
		if (status === "running" || status === "unknown") continue;
		const seen = readIfExists(path.join(dir, "seen")) !== undefined;
		if (!seen && now - jobAgeMs(dir) < JOB_RETENTION_MS) continue;
		fs.rmSync(dir, { recursive: true, force: true });
		announced.delete(id);
		removed.push(id);
	}
	return removed;
}

/** Age of a job, from its newest file: a recently written log is activity. */
function jobAgeMs(dir: string): number {
	try {
		const newest = fs.readdirSync(dir).reduce((latest, name) => {
			const mtime = fs.statSync(path.join(dir, name)).mtimeMs;
			return mtime > latest ? mtime : latest;
		}, 0);
		return Date.now() - newest;
	} catch {
		return 0;
	}
}

/** Refresh the indicator's count and repaint the footer only when it changed. */
function refreshRunningCount(): void {
	const running = countRunning(currentOwner);
	if (running === runningJobs) return;
	runningJobs = running;
	requestFooterRender();
}

/**
 * A job just started: recount and repaint unconditionally.
 *
 * refreshRunningCount() alone is not enough here. The footer section renders
 * runningJobs and the repaint is requested only when the count changes, but the
 * count is updated before the repaint is queued — so by the time the footer
 * redraws, the value it compares against already matches and nothing is drawn.
 * That is why the indicator only appeared after /reload, which resets
 * runningJobs to 0 and makes the next refresh look like a change.
 */
function onJobStarted(): void {
	runningJobs = countRunning(currentOwner);
	requestFooterRender();
}

/**
 * Put the "waiting on N background tasks" indicator inline at the end of the
 * stats line. The footer itself belongs to footer-host, so this registers a
 * section rather than replacing it.
 */
function registerJobIndicator(): () => void {
	return registerFooterSection({
		id: "background-jobs",
		order: 20,
		attachTo: "last",
		// Directly after the stats text, not right-aligned against the edge
		placement: "after",
		render: (env) => {
			if (runningJobs === 0) return undefined;
			const noun = runningJobs === 1 ? "job" : "jobs";
			return env.theme.fg("dim", `${runningJobs} ${noun}`);
		},
	});
}

function summarizeJob(id: string): string {
	const status = statusLabel(id, jobStatus(id));
	const exitCode = readIfExists(path.join(jobDir(id), "exit"));
	const cmd = readIfExists(path.join(jobDir(id), "cmd")) ?? "(unknown command)";
	const code = exitCode === undefined ? "" : ` exit=${exitCode}`;
	return `${id}  ${status}${code}  ${cmd}`;
}

function startJob(command: string, cwd: string, owner: string): string {
	const { id } = createJob(command, cwd, owner);
	const dir = jobDir(id);
	const statusFile = path.join(dir, "status");
	const exitFile = path.join(dir, "exit");
	const logFile = path.join(dir, "log");

	const wrapper = [
		`cd ${JSON.stringify(cwd)}`,
		`{ ${command} ; } > ${JSON.stringify(logFile)} 2>&1`,
		`code=$?`,
		`echo $code > ${JSON.stringify(exitFile)}`,
		`echo exited > ${JSON.stringify(statusFile)}`,
	].join("\n");

	// detached + stdio ignore so the job outlives this process and never holds it open
	const child = spawn("bash", ["-c", wrapper], {
		detached: true,
		stdio: "ignore",
	});
	child.unref();
	fs.writeFileSync(path.join(dir, "pid"), String(child.pid));
	return id;
}

/**
 * Write a job's directory and metadata without starting anything. background-bash
 * uses it for a command that is already running under Pi: that command's own
 * output becomes the log, so no wrapper is spawned and the log is not truncated.
 */
function createJob(command: string, cwd: string, owner: string): { id: string; log: string } {
	fs.mkdirSync(JOBS_DIR, { recursive: true });
	const id = `job-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
	const dir = jobDir(id);
	fs.mkdirSync(dir, { recursive: true });
	const log = path.join(dir, "log");
	fs.writeFileSync(path.join(dir, "cmd"), `${command}  (in ${cwd})`);
	fs.writeFileSync(path.join(dir, "owner"), owner);
	fs.writeFileSync(path.join(dir, "status"), "running");
	return { id, log };
}

/** Abort handle of each moved-in job: there is no wrapper process to signal instead. */
const adoptedAborts = new Map<string, () => void>();

/** Registers the still-running command behind a moved-in job, so stopping the job stops it. */
function adoptRunningJob(id: string, abort: () => void): void {
	adoptedAborts.set(id, abort);
}

/** Records a moved-in job's outcome once its process exits. */
function finishJob(id: string, exitCode: number | null): void {
	const dir = jobDir(id);
	adoptedAborts.delete(id);
	// The job directory can already be gone (cleanup, or a removed job), so never throw here.
	try {
		fs.writeFileSync(path.join(dir, "exit"), exitCode === null ? "signal" : String(exitCode));
		fs.writeFileSync(path.join(dir, "status"), "exited");
	} catch {
		return;
	}
}

function stopJob(id: string): string {
	const abort = adoptedAborts.get(id);
	if (abort !== undefined) {
		abort();
		fs.writeFileSync(path.join(jobDir(id), "status"), "stopped");
		return `${id}: aborted the moved-in command`;
	}
	const pidText = readIfExists(path.join(jobDir(id), "pid"));
	if (pidText === undefined) return `${id}: no pid recorded`;
	const pid = Number(pidText);
	if (!isAlive(pid)) return `${id}: already finished`;
	process.kill(-pid, "SIGTERM");
	fs.writeFileSync(path.join(jobDir(id), "status"), "stopped");
	return `${id}: sent SIGTERM to process group ${pid}`;
}













export default function (pi: ExtensionAPI) {
	let poller: ReturnType<typeof setInterval> | undefined;
/** Removes the footer indicator; set while the footer section is registered. */
let unregisterIndicator: (() => void) | undefined;

	const pollJobs = () => {
		const owner = currentOwner;
		if (owner === undefined) return;
		for (const id of listJobIds()) {
			if (announced.has(id)) continue;
			// Only wake the session that started the job. Unowned jobs (from older
			// versions) are never announced, since they cannot be attributed.
			if (readOwner(id) !== owner) continue;
			const status = jobStatus(id);
			// "starting" is not a finished job: announcing it would wake the session
			// with a bogus exit code before the wrapper has even written its log.
			if (status === "unknown" || status === "running" || status === "starting") continue;
			announced.add(id);
			refreshRunningCount();
			const exitCode = readIfExists(path.join(jobDir(id), "exit")) ?? "?";
			const cmd = readIfExists(path.join(jobDir(id), "cmd")) ?? "";
			pi.sendMessage(
				{
					customType: "background-job",
					content: [
						`Background job ${id} finished (${status}, exit=${exitCode}).`,
						`Command: ${cmd}`,
						`Output tail:`,
						tailLog(id),
						`Use background_status with id "${id}" for a fresh tail.`,
					].join("\n"),
					display: true,
				},
				{ triggerTurn: true },
			);
		}
	};

	pi.on("session_start", (_event, ctx) => {
		fs.mkdirSync(JOBS_DIR, { recursive: true });
		currentOwner = ctx.sessionManager.getSessionId();
		// background-bash moves running commands into this table, so it needs startJob
		// background-bash moves running commands into this table, so it needs these
		(globalThis as Record<string, unknown>).__piBackgroundJobs = {
			createJob,
			adoptRunningJob,
			finishJob,
		} satisfies BackgroundJobsBridge;
		for (const id of listJobIds()) {
			if (readOwner(id) !== currentOwner) continue;
			const status = jobStatus(id);
			if (status !== "unknown" && status !== "running") announced.add(id);
		}
		// pollJobs first: a live job may already be running, and only a state change
		// triggers a repaint, so the count must be read before the first paint.
		pollJobs();
		// Drop finished jobs that were already read, and unread ones past retention.
		sweepFinishedJobs();
		refreshRunningCount();
		unregisterIndicator?.();
		unregisterIndicator = registerJobIndicator();
		poller = setInterval(pollJobs, POLL_INTERVAL_MS);
	});

	pi.on("session_shutdown", () => {
		unregisterIndicator?.();
		unregisterIndicator = undefined;
		if (poller !== undefined) clearInterval(poller);
		poller = undefined;
		currentOwner = undefined;
	});

	pi.registerTool({
		name: "background_run",
		label: "Run in background",
		description:
			"Start a shell command in the background. Returns a job ID immediately; when the command exits, a message wakes this session with its exit code and output tail. Use for long builds, clones, installs, or test runs.",
		parameters: Type.Object({
			command: Type.String({ description: "Shell command to run" }),
			cwd: Type.Optional(Type.String({ description: "Working directory, defaults to the session cwd" })),
		}),
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			const cwd = params.cwd ?? ctx.cwd;
			const id = startJob(params.command, cwd, ctx.sessionManager.getSessionId());
			onJobStarted();
			return {
				content: [
					{
						type: "text",
						text: `Started ${id} in ${cwd}. I will be woken when it exits. Check progress with background_status id="${id}".`,
					},
				],
				details: { id, command: params.command, cwd },
			};
		},
	});

	pi.registerTool({
		name: "background_status",
		label: "Check background jobs",
		description:
			"List background jobs, or pass an id to get one job's status, exit code, and output tail. Pass stop=true to terminate a running job.",
		parameters: Type.Object({
			id: Type.Optional(Type.String({ description: "Job ID; omit to list all jobs" })),
			stop: Type.Optional(Type.Boolean({ description: "Terminate the job instead of reading it" })),
			cleanup: Type.Optional(Type.Boolean({ description: "Delete the job's files once you have read the result" })),
		}),
		async execute(_toolCallId, params, _signal, _onUpdate) {
			if (params.id === undefined) {
				const ids = listJobIds();
				if (ids.length === 0) return { content: [{ type: "text", text: "No background jobs." }], details: {} };
				return {
					content: [{ type: "text", text: ids.map(summarizeJob).join("\n") }],
					details: { ids },
				};
			}

			const id = params.id;
			if (!fs.existsSync(jobDir(id))) {
				return { content: [{ type: "text", text: `No such job: ${id}` }], details: {} };
			}
			if (params.cleanup === true) {
				fs.rmSync(jobDir(id), { recursive: true, force: true });
				announced.delete(id);
				refreshRunningCount();
				return { content: [{ type: "text", text: `Removed ${id}.` }], details: { id } };
			}
			if (params.stop === true) {
				const result = stopJob(id);
				refreshRunningCount();
				return { content: [{ type: "text", text: result }], details: { id } };
			}

			const status = jobStatus(id);
			// Polling a live job must not swallow its wake-up: only a finished job is
			// marked announced, and only a finished job's files are removed.
			const finished = status !== "running" && status !== "starting";
			if (finished) announced.add(id);
			const summary = summarizeJob(id);
			const log = tailLog(id);
			// The result is captured before the files go: reading a finished job is
			// the last use of its directory, so it is deleted by default.
			if (finished) fs.rmSync(jobDir(id), { recursive: true, force: true });
			refreshRunningCount();
			return {
				content: [
					{
						type: "text",
						text: `${summary}\n\n${log}${finished ? "\n\n(Job files removed after reading.)" : ""}`,
					},
				],
				details: { id },
			};
		},
	});
}
