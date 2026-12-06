// State derivation, ported from derive() in frontend/static/app.js.
import { gpuKey } from "./format.ts";

export interface Ev {
	t: string;
	agent_id?: string | null;
	parent_id?: string | null;
	kind: string;
	gpu_type?: string | null;
	gpu_count?: number;
	cost_usd?: number;
	payload?: Record<string, any>;
}

export interface Agent {
	id: string;
	parents: string[];
	gen: number;
	island: number;
	skills: string[];
	status: string;
	idea: { title: string; text: string } | null;
	experiments: { exp: string; gpu: string | null | undefined; status: string; t: string; cost: number | undefined }[];
	gpus: Record<string, number>;
	spent: number;
	verdicts: any[];
	wins: number;
	passes: number;
	best: number | null;
	findings: { t: string; text: string }[];
	spawned: string | null;
	mode: string;
	reason: string;
	provider: string | null;
	events: Ev[];
	submitted: number;
	activeGpu?: string | null;
	method?: string;
	lastEv?: Ev;
}

export interface Finding {
	type: "promoted" | "pass" | "finding" | "fail" | "selection";
	agent: string;
	t: string;
	title: string;
	text: string;
	beats?: boolean;
}

export interface Derived {
	agents: Map<string, Agent>;
	events: Ev[];
	main: Ev[];
	attention: Ev[];
	findings: Finding[];
	open: Map<string, { agent: string; gpu: string | null | undefined; n: number; t: string }>;
	spent: number;
	experiments: number;
	passes: number;
	verdicts: number;
	submitted: number;
	champion: string | null;
	promotions: { t: string; agent: string; caption: string; level?: string }[];
	passSeries: string[];
	now: Date;
	gpuNow: number;
	byGpu: Record<string, number>;
	killswitch: boolean;
	leaderboard: any[];
	selections: Ev[];
	billing: { total: number; by_item: Record<string, number>; cap: number; t: string } | null;
}

const SYSTEM = new Set(["orchestrator", "watchdog", "verifier"]);

export function derive(events: Ev[], extra: { agents?: any[]; leaderboard?: any[]; billing?: { total_usd: number; by_item: Record<string, number>; cap?: number; since: string } }): Derived {
	const agents = new Map<string, Agent>();
	const ensure = (id: string) => {
		let a = agents.get(id);
		if (!a) {
			a = { id, parents: [], gen: 0, island: 0, skills: [], status: "running", idea: null, experiments: [], gpus: {}, spent: 0, verdicts: [], wins: 0, passes: 0, best: null, findings: [], spawned: null, mode: "seed", reason: "", provider: null, events: [], submitted: 0 };
			agents.set(id, a);
		}
		return a;
	};
	const S: Derived = {
		agents, events, main: [], attention: [], findings: [], open: new Map(), spent: 0, experiments: 0,
		passes: 0, verdicts: 0, submitted: 0, champion: null, promotions: [], passSeries: [], now: new Date(),
		gpuNow: 0, byGpu: {}, killswitch: false, leaderboard: [], selections: [], billing: null,
	};
	for (const e of events) {
		const id = e.agent_id;
		const p = e.payload || {};
		S.spent += Number(e.cost_usd || 0);
		if (e.kind === "attention") {
			S.attention.push(e);
			S.main.push(e);
			continue;
		}
		if (e.kind === "killswitch") S.killswitch = !!p.on;
		if (e.kind === "selection") S.selections.push(e);
		if (!id || SYSTEM.has(id)) S.main.push(e);
		if (!id || SYSTEM.has(id)) continue;
		const a = ensure(id);
		a.events.push(e);
		a.spent += Number(e.cost_usd || 0);
		switch (e.kind) {
			case "agent_spawned":
				a.spawned = e.t; a.parents = p.parents || (e.parent_id ? [e.parent_id] : []); a.gen = p.gen ?? 0;
				a.island = p.island ?? 0; a.skills = [...(p.skills || [])];
				a.mode = p.mode || (a.parents.length > 1 ? "crossover" : a.parents.length ? "child" : "seed");
				a.reason = p.reason || ""; a.provider = p.model || p.provider || null; S.main.push(e);
				break;
			case "idea":
				a.idea = { title: p.title || "", text: p.text || "" };
				break;
			case "skill_injected":
				for (const sk of p.skills || (p.skill ? [p.skill] : [])) if (!a.skills.includes(sk)) a.skills.push(sk);
				S.main.push(e);
				break;
			case "experiment_started":
				S.open.set(p.exp_id || id + e.t, { agent: id, gpu: e.gpu_type, n: e.gpu_count || 1, t: e.t });
				break;
			case "experiment_finished": {
				S.open.delete(p.exp_id || "");
				S.experiments++;
				a.experiments.push({ exp: p.exp_id, gpu: e.gpu_type, status: p.status, t: e.t, cost: e.cost_usd });
				const g = gpuKey(e.gpu_type);
				a.gpus[g] = (a.gpus[g] || 0) + 1;
				S.byGpu[g] = (S.byGpu[g] || 0) + 1;
				break;
			}
			case "candidate_submitted":
				S.submitted++; a.submitted++; S.main.push(e);
				break;
			case "candidate_rejected":
				S.main.push(e);
				break;
			case "verdict":
				S.verdicts++;
				a.verdicts.push({ ...p, t: e.t });
				if (p.pass) { a.passes++; S.passes++; S.passSeries.push(e.t); }
				if (p.beats_champion) a.wins++;
				if (p.rating != null) a.best = Math.max(a.best ?? -1e9, p.rating);
				S.findings.push({ type: p.pass ? "pass" : "fail", agent: id, t: e.t, title: p.pass ? "Passed the verifier" : "Rejected by the verifier", text: (p.exp_id || "") + (p.reason ? " · " + p.reason : ""), beats: p.beats_champion });
				break;
			case "promoted":
				S.champion = id;
				S.promotions.push({ t: e.t, agent: id, caption: p.caption || `${id} takes the lead`, level: p.level });
				S.findings.push({ type: "promoted", agent: id, t: e.t, title: p.caption || "New best result", text: `${p.exp_id || ""}${p.level ? " · level: " + p.level : ""}` });
				S.main.push(e);
				break;
			case "finding":
				a.findings.push({ t: e.t, text: p.text });
				S.findings.push({ type: "finding", agent: id, t: e.t, title: p.title || "Finding", text: p.text || "" });
				break;
			case "agent_killed":
				a.status = "killed"; S.main.push(e);
				break;
			case "agent_finished":
				a.status = "finished"; S.main.push(e);
				break;
			case "provider_switch":
				a.provider = p.to || a.provider;
				S.main.push(e);
				break;
			case "nudge": case "gpu_decision": case "budget_exceeded": case "llm_429":
				S.main.push(e);
				break;
		}
	}
	for (const o of S.open.values()) {
		S.gpuNow += o.n;
		const a = agents.get(o.agent);
		if (a) a.activeGpu = o.gpu;
	}
	for (const x of extra.agents || []) {
		const a = ensure(x.agent_id);
		if (x.status) a.status = x.status;
		if (x.skills?.length) a.skills = [...new Set([...a.skills, ...x.skills])];
		if (!a.parents.length && (x.parents?.length || x.parent_id)) a.parents = x.parents?.length ? x.parents : [x.parent_id];
		if (x.island != null) a.island = x.island;
	}
	if (extra.billing) S.billing = { total: Number(extra.billing.total_usd || 0), by_item: extra.billing.by_item || {}, cap: Number(extra.billing.cap || 0), t: extra.billing.since || "" };
	S.leaderboard = extra.leaderboard || [];
	for (const l of S.leaderboard) {
		const a = agents.get(l.agent_id);
		if (a && l.method_md) a.method = l.method_md;
	}
	if (!S.champion && S.leaderboard[0]) S.champion = S.leaderboard[0].agent_id;
	const genOf = (a: Agent, seen = new Set<string>()): number => {
		if (seen.has(a.id)) return 0;
		seen.add(a.id);
		const ps = a.parents.map((p) => agents.get(p)).filter((x): x is Agent => !!x);
		return ps.length ? 1 + Math.max(...ps.map((q) => genOf(q, seen))) : 0;
	};
	for (const a of agents.values()) {
		a.gen = Math.max(a.gen || 0, genOf(a));
		a.lastEv = a.events[a.events.length - 1];
	}
	S.findings.sort((x, y) => new Date(y.t).getTime() - new Date(x.t).getTime());
	return S;
}
