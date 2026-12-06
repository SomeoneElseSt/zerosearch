# STATUS: loop, persona, Pi extension

## What works
- `lab/loop/loop.yaml` - the 8 contract steps (`orient`, `hypothesis`, `research`, `look`,
  `check_x`, `diverge`, `data`, `reflect`), each with short concrete `instructions`, 2-4 Snap
  noul criteria phrased about the agent's written entry, and attached `skills`. Director
  `role_overrides` for `hypothesis` (portfolio bet: which direction wins or fails, expected
  researcher result, what would change its mind), `research` (task graph, diversity, read child
  findings) and `look` (read findings/results instead of renders). `threshold: 0.5` and the
  `gates.experiment.ready` question are set.
- `lab/loop/skills/` - adapted `lit-review`, `contrarian`, `orthogonal-ideas`,
  `old-ideas-remix`, `retrospective`, `scale-test` (rewritten for the lab `zs` commands:
  `zs finding`, `zs task`, `zs loop`, no live-run archive/leaderboard), plus new `data-check`
  (sources from DATA_SOURCES.md / CITYZERO_FINDINGS.md, augmentation, filtering, subsampling)
  and `feed-reading` (skim the feed of HF trending papers, newest arXiv and community items,
  pick 1-3 transferable ones, open them, say what to borrow).
  Attached: scale-test -> hypothesis, retrospective -> look, feed-reading -> check_x,
  orthogonal/contrarian/old-ideas-remix/lit-review -> diverge, data-check -> data.
- `lab/agent/persona.md` - ONE persona for both roles with `{role}`, `{task}`, `{problem}`.
  Explains the loop, `zs loop done <step> "<entry>"`, Snap judging and failed-criteria feedback,
  the experiment gate, and the practical tools/data/run/candidate rules reused from
  `orchestrator/briefs.py` (worker docs, `/data`, `/runs`, WORK_DIR, splat.ply, coverage,
  scale test, GPU image contents).
- `lab/agent/extensions/research-loop.ts` - on `session_start` and after any bash tool result
  whose command contains `zs loop`: GET `/loop/<agent_id>` and GET `/loop` (cached). Injects the
  current step's instructions (role override applied) plus each attached skill's body once per
  `cycle:step`; footer checklist `cycle N  ✓orient ·hyp ...`. Reads `/opt/zslab/config.json`
  (override `ZSLAB_CONFIG`) and `ZEROSEARCH_TOKEN`; skills are looked up in
  `$ZSLAB_LOOP_DIR/skills`, `/opt/zslab/loop/skills`, `lab/loop/skills` next to the extension,
  then `./lab/loop/skills`. Hub/network failures log one line and are otherwise ignored.
  `footer-host.ts` is copied unchanged from `sandbox/agent/extensions/`.
- Failed-step feedback in the same extension: after a `zs loop done <step>` bash call it uses
  the refreshed `GET /loop/<agent_id>` log (not the CLI's human text): the newest entry for
  that step with `ok: false` injects "You have not sufficiently done <Step title>. Missing:"
  plus each failed criterion question and the first 5 non-empty instruction lines. A
  `zs experiment run` whose output has a final `ZS_RESULT {json}` line with
  `status: "loop_gate"` injects "Experiment refused: you have not sufficiently done <steps>.
  Do those first.", using `missing: [{step, question, p}]` when present and `reason` otherwise.
  Plain human text is never parsed; without `ZS_RESULT` nothing is injected.

## How it was tested
- `python3 lab/loop/test_loop.py` -> `OK: 8 steps, 24 criteria`. It parses loop.yaml and checks
  the exact contract step ids, instructions, 2-4 question criteria per step, that every
  referenced skill exists, director overrides on research/look, the gate and the threshold.
- Extension syntax was parsed with the jiti/Babel transform that ships inside the installed
  `@earendil-works/pi-coding-agent` 1.8.0: both `research-loop.ts` and `footer-host.ts` transform
  cleanly. The feedback hooks were exercised with a throwaway local harness using the real
  formats: a hub log entry with `failed: [{name, question, p_yes}]` (loop-done), a `ZS_RESULT`
  line with `status: loop_gate` + `missing: [{step, question, p}]` (gate), a gate result with
  only `reason`, plain human `zs` text (must inject nothing), and non-JSON output (must inject
  nothing). All produced the expected messages.
- No `tsc` is installed in the repo or globally, and I did not install anything locally
  (contract: ask first). So there is no full type-check yet.

## What is left
- Full type-check (`tsc --noEmit`) once a TypeScript compiler is available, and a live run of
  the extension inside a lab sandbox against a real `zslab-hub` (needs the hub and runner panes).
- Skill text is loaded from a local loop directory; if the runner does not ship
  `lab/loop/skills/` into the sandbox, `ZSLAB_LOOP_DIR` (or a hub endpoint serving skill text)
  is needed. Instructions are still injected without it.
- The footer/checklist assumes `GET /loop/<agent_id>` returns
  `{cycle, steps_done, current_step}` as in the contract.
