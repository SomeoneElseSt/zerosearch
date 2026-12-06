# Brief: terminal version of the zerosearch dashboard (additive)

Build a terminal UI that mirrors the existing web dashboard (frontend/static/{index.html,app.js,style.css}) using the `tui` npm package (vercel-labs/tui, already installed at repo root via pnpm; read node_modules/tui README/docs first). TypeScript, pnpm.

Scope — same 4 views as the web UI, switchable by keys (1-4 / tab), auto-refresh every ~5 s:
1. Overview — killswitch state, agents by status, spend vs $150 cap, champion, verdict counts, recent attention events (warn/critical highlighted).
2. Main agent / agents — table of all agents: id (short), island, generation, model, skills, status, spent, last progress/activity; select one to tail its live transcript (rpc.jsonl via the same endpoint app.js uses).
3. Lineage — the parent→child tree of agents/experiments as an indented tree with selections + verdicts.
4. Findings — findings/verdicts/selection events feed, newest first.

Rules:
- Data: read-only, from the same API the web frontend uses (https://stiven-martinez--zerosearch-frontend-web.us-east.modal.run/api/... — see app.js for exact endpoints and how it derives state). No writes, no killswitch control, no tokens.
- Completely additive: put it in a new folder tui/ (own entry, e.g. `pnpm tsx tui/main.ts` or a package script `pnpm dash`). Do NOT modify frontend/, hub/, orchestrator/, gateway/, verifier/ or anything Modal-deployed. Do NOT deploy anything. An overnight run is LIVE — never touch the killswitch or Modal apps.
- No dark/light mode toggle.
- Follow ~/.claude/CLAUDE.md style (flat code, early returns, no mocks; test against the live API).
- Don't commit. When done, report how to run it and a screenshot-ish text capture of each view.
