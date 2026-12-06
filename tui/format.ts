// Shared formatting helpers + the event->text mapping, ported from frontend/static/app.js.
import type { Ev } from "./derive.ts";

export const fmtMoney = (v: number | null | undefined) => "$" + (v || 0).toFixed((v || 0) >= 100 ? 0 : 2);

export const fmtTime = (t: string | number | Date) =>
	new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export function ago(t: string | number | Date, now: Date | number) {
	const s = Math.max(0, (Number(now) - new Date(t).getTime()) / 1000);
	if (s < 60) return `${Math.floor(s)}s ago`;
	if (s < 3600) return `${Math.floor(s / 60)}m ago`;
	return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m ago`;
}

export const gpuKey = (g: string | null | undefined) => String(g || "cpu").replace("-80GB", "");

// "9f85bef3...-a1-g0-005" -> "a1-g0-005" (same regex as the lineage nodes)
export const shortId = (id: string) => id.replace(/^.+-(a\d+-g\d+-\d+)$/, "$1");

const cut = (s: unknown, n: number) => {
	const flat = String(s ?? "").replace(/\s+/g, " ").trim();
	return flat.length > n ? flat.slice(0, n) + "…" : flat;
};

// KIND_TEXT from app.js: [what, detail]
export function describe(e: Ev): [string, string] {
	const p = e.payload || {};
	switch (e.kind) {
		case "agent_spawned":
			return [`Spawned ${e.agent_id}`, `${p.mode || "seed"}${p.parents?.length ? " of " + p.parents.join(" × ") : ""} · skills: ${(p.skills || []).join(", ")}${p.reason ? " · " + p.reason : ""}`];
		case "idea":
			return [`Idea: ${p.title || ""}`, p.text || ""];
		case "experiment_started":
			return [`Experiment ${p.exp_id || ""} started`, `${e.gpu_type || "CPU"} · ${(p.tiles || []).length} tile(s)`];
		case "experiment_finished":
			return [`Experiment ${p.exp_id || ""} ${p.status || "finished"}`, `${e.gpu_type || "CPU"} · ${fmtMoney(e.cost_usd)}${p.note ? " · " + p.note : ""}`];
		case "candidate_submitted":
			return [`Submitted ${p.exp_id || ""} for judging`, ""];
		case "candidate_rejected":
			return [`Submission rejected: ${p.exp_id || ""}`, p.reason || ""];
		case "verdict":
			return [p.pass ? "Verifier: pass" : "Verifier: fail", `${p.exp_id || ""}${p.beats_champion ? " · beats the current best" : ""}${p.reason ? " · " + p.reason : ""}`];
		case "promoted":
			return [`New best: ${e.agent_id}`, p.caption || ""];
		case "finding":
			return ["Finding", p.text || ""];
		case "skill_injected": {
			const sks: string[] = p.skills || (p.skill ? [p.skill] : []);
			return [`Injected skill${sks.length > 1 ? "s" : ""} ${sks.map((k) => `“${k}”`).join(", ")} into ${e.agent_id}`, p.reason || ""];
		}
		case "skill_created":
			return [`Main agent authored skill “${p.name || "?"}”`, [p.description, p.evidence?.length ? `evidence: ${p.evidence.join(", ")}` : ""].filter(Boolean).join(" · ")];
		case "nudge":
			return p.by === "main_agent"
				? [`Main agent steered ${e.agent_id || ""}`, `${p.message || ""}${p.reason ? " · why: " + p.reason : ""}`]
				: [`Nudged ${e.agent_id || ""}`, p.operator ? `operator: ${p.message || ""}` : p.reason || ""];
		case "agent_killed":
			return [`Killed ${e.agent_id}`, p.reason || ""];
		case "agent_finished":
			return [`${e.agent_id} finished`, p.reason || ""];
		case "gpu_decision":
			return [`GPU ${p.granted || e.gpu_type} granted to ${e.agent_id}`, `asked ${p.requested || "?"} · ${p.reason || ""}`];
		case "provider_switch":
			return [`${e.agent_id} switched model`, `${p.from || ""} → ${p.to || ""} · ${p.reason || ""}`];
		case "budget_exceeded":
			return [`${e.agent_id} hit its budget`, `${fmtMoney(p.spent)} of ${fmtMoney(p.cap)}`];
		case "spend": {
			const top = Object.entries((p.by_item as Record<string, number>) || {}).slice(0, 3).map(([k, v]) => `${k.replace(/^(ep-)?zerosearch-/, "")} ${fmtMoney(v)}`).join(" · ");
			return [`Spend ${fmtMoney(p.total_usd)} of ${fmtMoney(p.cap)} (Modal billing)`, top];
		}
		case "attention": {
			const label = p.severity === "critical" ? "Critical alert" : "Warning";
			return [`${label} · ${p.source || "System"}`, [p.message, p.fix && `Fix: ${p.fix}`].filter(Boolean).join(" · ")];
		}
		case "killswitch":
			return [`Kill switch ${p.on ? "ON" : "off"}`, ""];
		case "llm_429":
			return [`${e.agent_id || "agent"} rate-limited`, "retrying with backoff"];
		case "selection": {
			if (!p.picked_agent) return ["Main agent picked no parent", [p.method, p.reason].filter(Boolean).join(" · ")];
			return [`Main agent picked ${p.picked_agent}`, [p.picked_exp, p.method === "main_agent" ? p.model : p.method, p.reason].filter(Boolean).join(" · ")];
		}
		case "progress":
			return [`turn ${p.turn ?? "?"} · ${Math.round((p.turn_age_s || 0) / 60)}m in${p.silent_s ? ` · ${Math.round(p.silent_s / 60)}m silent` : ""}`, p.activity || ""];
		default:
			return [e.kind.replace(/_/g, " "), cut(JSON.stringify(p), 140)];
	}
}

// Whether an event is attributed to the orchestrator rather than a research agent (feed "who").
export function isMainEvent(e: Ev) {
	return !e.agent_id || ["orchestrator", "watchdog", "verifier"].includes(e.agent_id) ||
		["agent_spawned", "skill_injected", "nudge", "gpu_decision", "promoted", "attention"].includes(e.kind);
}

// ---------- live transcript (session/rpc.jsonl) ----------
export interface RpcItem {
	cls: "cmd" | "sys" | "asst" | "usr" | "tool" | "res" | "turn";
	tag: string;
	text: string;
}

// Port of rpcLine() from app.js, returning plain text instead of HTML.
export function rpcLine(r: any): RpcItem | null {
	if (r.dir === "cmd") {
		const msg = r.message ? `: ${cut(r.message, 160)}` : "";
		return { cls: "cmd", tag: "orchestrator →", text: `${r.cmd || ""}${msg}` };
	}
	if (r.driver) {
		const label = { ready: `session ready ${r.session_id || ""}`, error: `driver error: ${cut(r.message, 160)}`,
			provider_switch: `provider ${r.from || "?"} → ${r.to || "?"}` }[r.driver as string];
		return label ? { cls: "sys", tag: "", text: label } : null;
	}
	const t = r.type;
	if (t === "message_end" && r.message) {
		if (r.message.role === "toolResult") return null; // same payload as tool_execution_end
		const content = r.message.content;
		const body = Array.isArray(content) ? content.map((b: any) => b.text || "").join("") : String(content || "");
		if (!body.trim()) return null;
		return { cls: r.message.role === "assistant" ? "asst" : "usr", tag: r.message.role || "?", text: cut(body, 380) };
	}
	if (t === "tool_call" || t === "tool_execution_start") {
		const args = r.input ?? r.args ?? r.arguments ?? r.tool_input ?? "";
		const argText = typeof args === "string" ? args : args?.command ?? JSON.stringify(args);
		return { cls: "tool", tag: "tool call", text: `${r.name || r.tool || r.toolName || r.tool_name || "?"} ${cut(argText, 180)}` };
	}
	if (t === "tool_result" || t === "tool_execution_end") {
		const raw = r.result ?? r.output;
		const s = typeof raw === "string" ? raw
			: Array.isArray(raw?.content) ? raw.content.map((b: any) => b.text || "").join("")
			: raw?.structuredContent?.output ?? JSON.stringify(raw ?? "");
		return { cls: "res", tag: r.isError ? "result (err)" : "result", text: cut(s, 220) };
	}
	if (t === "agent_start" || t === "turn_start") return { cls: "turn", tag: "", text: "── turn started ──" };
	if (t === "agent_settled") return { cls: "turn", tag: "", text: "── turn settled ──" };
	if (t === "response" && r.success === false) return { cls: "sys", tag: "", text: cut(r.error || "command failed", 200) };
	return null;
}

export function parseRpc(text: string, keep = 400): RpcItem[] {
	const items: RpcItem[] = [];
	for (const line of text.trim().split("\n").slice(-keep)) {
		let r: any;
		try {
			r = JSON.parse(line);
		} catch {
			continue;
		}
		const item = rpcLine(r);
		if (item) items.push(item);
	}
	return items;
}
