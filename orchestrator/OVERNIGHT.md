# Overnight run config (woolly-gong, Sat Dec 5) — needs Steve's OK

Window: launch ~21:30 PST → deadline 11:00 PST Sun (13.5 h). Submission 12:30.
Credits: $250 total. **Overnight hard cap $150**, $40 reserved for the final promoted run + demo, ~$60 slack.

## Launch
```
run.py start \
  --population 12 --islands 3 \
  --model-ids <deepseek-v4.1-flash>,<glm-5.4>,<qwen3.8-max>  # agents, round-robin, SubQ failover on 429
  --orchestrator-model-id <kimi-k3.1-pro> \   # main agent selection, Kimi K3.1 Pro (shared, per-token), failover subq-savant
  --checker-model-id <glm-5.3-flash> \         # goal checker, frequent + cheap
  --budget-cap 4 \               # $/agent (observed <$1/agent/25min); was 30
  --agent-max-seconds 2700 \     # 45 min, soft wrap-up steer already in brief
  --deadline-epoch <Sun 11:00 PST> \
  --hub-url ... --gateway-url ...
```

## Why these numbers
- 12 live agents ≈ 4 per model endpoint (shared limit ~16 in flight) → 429s rare; SubQ catches the rest.
- GPU: ~7 exps/agent/25 min, <3 GPU-min each, L4 → each agent averages ~0.3 GPU busy → ~4 of the 8 gateway slots in use. L4 ≈ $0.80/h → ~$3–4/h GPU.
- Turnover: 45-min agents × 12 → ~16 agents/h → ~220 agents overnight across ~15–18 generations.
- Verifier: ~$0.15/verify. Cap at **1 verify per agent (its best candidate) + 1 per 3 min globally** → ≤270 verifies ≈ $40.
- LLM tokens: unknown rate — first hour is the measurement (see checkpoints).

## Guardrails
- Global spend watcher: kill switch ON when total ≥ $150 (orchestrator checks `modal billing` / hub sum every 10 min).
- Per-agent cap $4 (gateway enforces). A100/H100 only for agents with a passing verdict (gateway policy).
- Explore → exploit annealing toward the deadline (already in GA).

## Checkpoints (woolly-gong watches)
- 22:00: first-hour spend vs plan (expect ≤ $10). If LLM tokens dominate, drop to 8 agents.
- Every hour: spend, verdict pass rate, champion changes. If no pass by 01:00, inject contrarian + old-ideas-remix wide.
- 07:00: freeze new seeds, exploit only.
- 10:00: promote champion to neighbourhood-scale run ($40 reserve).
