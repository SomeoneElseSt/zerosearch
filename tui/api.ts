// Read-only polling against the same API the web frontend proxies (/api/*).
import type { Ev } from "./derive.ts";
import { parseRpc, type RpcItem } from "./format.ts";

declare const process: { env: Record<string, string | undefined> };

const API = (process.env.ZEROSEARCH_API || "https://stiven-martinez--zerosearch-frontend-web.us-east.modal.run").replace(/\/$/, "");
const EVENT_LIMIT = 5000;
const CURSOR_OVERLAP_MS = 1000;
const POLL_MS = 5000;
const SNAPSHOT_POLL_MS = 15000;

export type Mode = "connecting" | "live" | "reconnecting";

export interface Store {
	mode: Mode;
	events: Ev[];
	snapshots: { agents?: any[]; leaderboard?: any[]; billing?: { total_usd: number; by_item: Record<string, number>; cap?: number; since: string } };
	lastChecked: Date | null;
	lastError: string;
}

export const store: Store = { mode: "connecting", events: [], snapshots: {}, lastChecked: null, lastError: "" };

async function getJSON(path: string) {
	try {
		const res = await fetch(API + path, { cache: "no-store", signal: AbortSignal.timeout(10000) });
		if (!res.ok) {
			store.lastError = `${res.status} ${path}`;
			return null;
		}
		return await res.json();
	} catch {
		store.lastError = `unreachable ${API}`;
		return null;
	}
}

// Cursor-overlap merge, same as mergeEvents() in app.js.
function mergeEvents(previous: Ev[], fresh: Ev[], since: string) {
	const overlapStart = Date.parse(since);
	const seen = new Set<string>();
	for (let i = previous.length - 1; i >= 0; i--) {
		if (Date.parse(previous[i].t) < overlapStart) break;
		seen.add(JSON.stringify(previous[i]));
	}
	const appended = fresh.filter((event) => {
		const key = JSON.stringify(event);
		if (seen.has(key)) return false;
		seen.add(key);
		return true;
	});
	if (!appended.length) return previous;
	return previous.concat(appended).sort((a, b) => a.t.localeCompare(b.t)).slice(-EVENT_LIMIT);
}

export async function pollEvents(onChange: () => void) {
	const last = store.events.at(-1)?.t;
	const since = last && new Date(Date.parse(last) - CURSOR_OVERLAP_MS).toISOString().replace("Z", "+00:00");
	const cursor = since ? `&since=${encodeURIComponent(since)}` : "";
	const result = await getJSON(`/api/events?limit=${EVENT_LIMIT}${cursor}`);
	const events = Array.isArray(result) ? result : result?.events;
	if (Array.isArray(events)) {
		const next = last && since ? mergeEvents(store.events, events, since) : events.slice().sort((a, b) => a.t.localeCompare(b.t));
		const changed = store.mode !== "live" || next !== store.events;
		store.events = next;
		store.mode = "live";
		store.lastChecked = new Date();
		if (changed) onChange();
	} else if (store.events.length) {
		store.mode = "reconnecting";
		onChange();
	}
}

// Real Modal spend since the first event (hour granularity, server-cached 2 min).
let lastBillingPoll = 0;
export async function pollBilling(onChange: () => void) {
	const since = store.events[0]?.t;
	if (!since || Date.now() - lastBillingPoll < 60000) return;
	lastBillingPoll = Date.now();
	const result = await getJSON(`/api/billing?since=${encodeURIComponent(since)}`);
	if (!result || typeof result.total_usd !== "number") return;
	if (JSON.stringify(result) === JSON.stringify(store.snapshots.billing)) return;
	store.snapshots.billing = result;
	onChange();
}

export async function pollSnapshots(onChange: () => void) {
	const [agents, leaderboard] = await Promise.all([getJSON("/api/agents"), getJSON("/api/leaderboard")]);
	const incoming = {
		agents: agents?.agents,
		leaderboard: leaderboard?.leaderboard || leaderboard?.candidates,
	};
	let changed = false;
	for (const [name, value] of Object.entries(incoming)) {
		if (!Array.isArray(value) || JSON.stringify(value) === JSON.stringify(store.snapshots[name as keyof typeof incoming])) continue;
		(store.snapshots as any)[name] = value;
		changed = true;
	}
	if (changed) onChange();
}

export function startPolling(onChange: () => void) {
	const events = async () => {
		await pollEvents(onChange);
		setTimeout(events, POLL_MS);
	};
	const snapshots = async () => {
		await pollSnapshots(onChange);
		await pollBilling(onChange);
		setTimeout(snapshots, SNAPSHOT_POLL_MS);
	};
	void events();
	void snapshots();
}

// ---------- live transcript tail ----------
const tail = { key: "", at: 0, items: [] as RpcItem[], state: "idle" as "idle" | "loading" | "ok" | "empty" | "error" };

export function tailState() {
	return tail;
}

// Refreshes the rpc.jsonl tail for an agent, at most every ~6s for the same one (as app.js does).
export async function refreshTranscript(agentId: string, onDone: () => void) {
	if (tail.key === agentId && Date.now() - tail.at < 6000) return;
	tail.key = agentId;
	tail.at = Date.now();
	tail.state = "loading";
	onDone();
	try {
		const res = await fetch(`${API}/api/runs/${encodeURIComponent(agentId)}/session/file?path=rpc.jsonl`, { cache: "no-store", signal: AbortSignal.timeout(25000) });
		const items = res.ok ? parseRpc(await res.text()) : [];
		if (tail.key !== agentId) return; // a newer selection took over
		tail.items = items;
		tail.state = res.ok ? (items.length ? "ok" : "empty") : res.status === 404 ? "empty" : "error";
	} catch {
		if (tail.key !== agentId) return;
		tail.state = "error";
	}
	onDone();
}
