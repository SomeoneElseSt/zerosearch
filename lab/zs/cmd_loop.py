"""zs loop - the research-loop checklist: status and step completion."""

import sys

import zslib

RECENT_ENTRIES = 3
ENTRY_PREVIEW_CHARS = 600


def register(subparsers) -> None:
    parser = subparsers.add_parser("loop", help="research loop status and step completion")
    inner = parser.add_subparsers(dest="loop_cmd", required=True)
    inner.add_parser("status", help="cycle, checklist and this cycle's notebook entries")
    done = inner.add_parser("done", help="submit an entry for a step; Snap judges it")
    done.add_argument("step", help="step id from loop.yaml (e.g. hypothesis)")
    done.add_argument("entry", help='the entry text, or "-" to read it from stdin')
    parser.set_defaults(fn=run)


def run(args) -> int:
    if args.loop_cmd == "status":
        return status()
    entry = sys.stdin.read() if args.entry == "-" else args.entry
    return done(args.step, entry)


def status() -> int:
    if not zslib.AGENT_ID:
        return zslib.fail("agent_id is not configured")
    loop_status, loop = zslib.hub("GET", "/loop")
    if loop_status != 200:
        return zslib.show(loop_status, loop)
    state_status, state = zslib.hub("GET", f"/loop/{zslib.AGENT_ID}")
    if state_status != 200:
        return zslib.show(state_status, state)

    done = set(state.get("steps_done") or [])
    print(f"cycle {state.get('cycle')} - current step: {state.get('current_step')}")
    for step in loop.get("steps") or []:
        mark = "x" if step.get("id") in done else " "
        print(f"  [{mark}] {step.get('id')}: {step.get('title') or ''}")

    entries = [entry for entry in state.get("log") or []
               if entry.get("cycle") == state.get("cycle")]
    for entry in entries[-RECENT_ENTRIES:]:
        mark = "ok" if entry.get("ok") else "FAILED"
        print(f"\n[{mark}] {entry.get('step')} @ {entry.get('t')}")
        text = str(entry.get("entry") or "")[:ENTRY_PREVIEW_CHARS]
        print("  " + text.replace("\n", "\n  "))
        for failure in entry.get("failed") or []:
            if isinstance(failure, dict):
                print(f"  - {failure.get('name')}: {failure.get('question')} "
                      f"(p={failure.get('p_yes')})")
            else:
                print(f"  - {failure}")
    return 0


def done(step: str, entry: str) -> int:
    if not zslib.AGENT_ID:
        return zslib.fail("agent_id is not configured")
    if not entry.strip():
        return zslib.fail("empty entry")
    status, payload = zslib.hub("POST", f"/loop/{zslib.AGENT_ID}/done",
                               {"step": step, "entry": entry})
    if status != 200:
        zslib.emit(payload)
        for failure in payload.get("failed") or []:
            print(f"failed: {failure.get('name')}: {failure.get('question')}")
        return 1
    if payload.get("ok"):
        print(f"passed {step} - next step: {payload.get('next_step')} "
              f"(cycle {payload.get('cycle')})")
        return 0
    print(f"not passed: {step}")
    for failure in payload.get("failed") or []:
        print(f"- {failure.get('name')}: {failure.get('question')} (p={failure.get('p_yes')})")
    return 1
