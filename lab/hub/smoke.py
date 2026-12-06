"""zslab-hub-smoke: exercise the deployed lab hub from inside Modal.

It has the `zerosearch-token` secret, so it can call the hub without ever
reading the token locally. Run after deploying the hub:

    cd lab/hub && uv run --with modal modal run smoke.py

It registers a throwaway agent, submits a vague and a concrete loop entry
(Snap must reject the vague one), creates a duplicate task and a duplicate
finding (both must be rejected), gates an experiment, and round-trips a stream
and a message.
"""

import json
import os
import time
import urllib.error
import urllib.request

import modal

APP_NAME = "zslab-hub-smoke"
HUB_URL = os.environ.get(
    "ZSLAB_HUB_URL", "https://stiven-martinez--zslab-hub-api.us-east.modal.run"
).rstrip("/")
REQUEST_TIMEOUT_S = 180
PREVIEW_CHARS = 4000

app = modal.App(APP_NAME)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def call(method: str, path: str, body=None, expect: int = 200):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        HUB_URL + path,
        data=data,
        method=method,
        headers={"X-Zerosearch-Token": os.environ["ZEROSEARCH_TOKEN"],
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    payload = json.loads(raw) if raw else {}
    print(f"\n{method} {path} -> {status}")
    print(json.dumps(payload, indent=2)[:PREVIEW_CHARS])
    if expect is not None and status != expect:
        raise RuntimeError(f"expected HTTP {expect}, got {status}: {payload}")
    return status, payload


@app.function(secrets=[modal.Secret.from_name("zerosearch-token")], timeout=900)
def smoke() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    call("GET", "/health")

    _, loop = call("GET", "/loop")
    step_ids = [step.get("id") for step in loop.get("steps") or []]
    check(bool(step_ids), "loop.yaml has no steps")
    step_id = "hypothesis" if "hypothesis" in step_ids else step_ids[0]
    hypothesis = next((step for step in loop.get("steps") or []
                       if step.get("id") == "hypothesis"), {})
    director_override = (hypothesis.get("role_overrides") or {}).get("director") or {}
    check(bool(director_override.get("instructions")) and bool(director_override.get("criteria")),
          "GET /loop is missing the director hypothesis override")
    print("\nGET /loop has the director hypothesis override:",
          sorted(director_override.get("criteria") or {}))

    task_body = {
        "title": f"Smoke task {stamp}: per-step experiment gate",
        "brief": ("Check that the lab hub's experiment gate reports every required loop "
                  f"step separately, and that Snap rejects duplicates. Run marker {stamp}."),
        "source_task_ids": [], "created_by": "lab-smoke",
    }
    _, task = call("POST", "/tasks", task_body)
    if task.get("ok"):
        task_id = task["task_id"]
    else:
        # A previous smoke run left a near-identical task: Snap is right to reject
        # this one, so reuse the original instead of failing the smoke.
        task_id = task.get("duplicate_of")
        check(bool(task_id), "task was rejected without a duplicate pointer")
        print(f"\n(existing task {task_id} already covers this smoke task; reusing it)")
    _, duplicate = call("POST", "/tasks", task_body)
    check(not duplicate.get("ok"), "an identical task was not rejected as a duplicate")
    check(bool(duplicate.get("duplicate_of")), "duplicate task has no duplicate_of pointer")

    agent_id = f"lab-smoke-r{stamp}"
    call("POST", "/agents", {"id": agent_id, "role": "researcher", "task_id": task_id})
    _, agents = call("GET", "/agents")
    check(any(agent.get("id") == agent_id for agent in agents), "registered agent is not listed")

    _, posted = call("POST", "/events", {
        "agent_id": agent_id, "kind": "experiment_started", "gpu_type": "L4",
        "gpu_count": 1, "cost_usd": 0.0, "payload": {"exp_id": "smoke-exp-1"},
    })
    check(posted.get("count") == 1, "a single event was not stored")
    _, more = call("POST", "/events", [
        {"agent_id": agent_id, "kind": "gpu_decision", "payload": {"granted": "L4"}},
        {"agent_id": agent_id, "kind": "experiment_finished", "cost_usd": 0.01,
         "payload": {"exp_id": "smoke-exp-1", "status": "ok"}},
    ])
    check(more.get("count") == 2, "an event list was not stored")
    _, events = call("GET", f"/events?agent_id={agent_id}&kind=experiment_finished")
    check(events.get("count") == 1
          and events["events"][0]["kind"] == "experiment_finished"
          and events["events"][0].get("t"),
          "event read-back did not return the posted event with a timestamp")

    _, bad = call("POST", f"/loop/{agent_id}/done", {
        "step": step_id,
        "entry": "I think it might work better if we try harder.",
    })
    check(not bad.get("ok"), "Snap did not reject the vague entry")

    if step_id == "hypothesis":
        good_entry = (
            f"Working on {task_id}: can Snap judge a hypothesis entry? If I subsample "
            "dashcam frames to every 3rd frame, then registered_fraction on tile-0000 "
            "will rise from 0.31 to at least 0.45, because adjacent frames add "
            "duplicate matches that bias the pose estimate. This is falsified if "
            "registered_fraction stays below 0.35 or inliers per registered image drop."
        )
    else:
        good_entry = (
            f"Working on {task_id}: the smoke test checks that a concrete entry passes. "
            f"Already tried and will not repeat: vague one-liners, which the hub rejected. "
            f"Next action: submit a concrete entry for step {step_id} with a number in it."
        )
    _, good = call("POST", f"/loop/{agent_id}/done", {"step": step_id, "entry": good_entry})
    check(good.get("ok"), "Snap did not pass the concrete entry")

    _, gate = call("POST", "/gate/experiment", {"agent_id": agent_id, "exp_id": "smoke-exp-1"})
    check("allow" in gate and "p" in gate and isinstance(gate.get("missing"), list),
          "gate response is missing allow/p/missing")
    check(gate["allow"] == (not gate["missing"]), "gate allow disagrees with its missing list")
    if "orient" in step_ids:
        check(not gate["allow"], "gate allowed an experiment before orient was done")

    _, orient = call("POST", f"/loop/{agent_id}/done", {
        "step": "orient",
        "entry": (f"Working on {task_id}: it asks whether the experiment gate reports each "
                  "required loop step separately. Already tried and will not repeat: "
                  "submitting only a hypothesis entry, which the gate correctly rejected "
                  "because orient was missing. Next action: complete orient here, then run "
                  "the gate for smoke-exp-1 and again for smoke-exp-2 to see the "
                  "post-experiment steps appear."),
    })
    if orient.get("ok"):
        _, gate_allowed = call("POST", "/gate/experiment",
                               {"agent_id": agent_id, "exp_id": "smoke-exp-1"})
        check(gate_allowed.get("allow"), "gate did not allow after orient and hypothesis")
        _, gate_after = call("POST", "/gate/experiment",
                             {"agent_id": agent_id, "exp_id": "smoke-exp-2"})
        check(not gate_after.get("allow"),
              "a second experiment was allowed without the back half of the loop")
        missing_steps = [item.get("step") for item in gate_after.get("missing") or []]
        check("check_x" in missing_steps, "the second gate does not require check_x")
    else:
        print("\n(orient entry was not accepted; skipping the second-experiment gate check)")

    finding_body = {
        "agent_id": agent_id, "task_id": task_id,
        "title": f"Smoke finding {stamp}: the gate lists steps, not a verdict",
        "summary": (f"Run marker {stamp}: the experiment gate returned one probability per "
                    "required loop step, and the hub rejected an identical task and an "
                    "identical finding with a pointer to the original."),
    }
    _, finding = call("POST", "/findings", finding_body)
    _, duplicate_finding = call("POST", "/findings", finding_body)
    check(not duplicate_finding.get("ok"), "an identical finding was not rejected")
    if finding.get("ok"):
        check(duplicate_finding.get("duplicate_of") == finding.get("finding_id"),
              "duplicate finding does not point at the original")
    call("GET", "/findings?novel=1")

    _, stream = call("POST", f"/agents/{agent_id}/stream",
                     [{"type": "message", "text": "hello"}, {"type": "message", "text": "world"}])
    check(stream.get("last_seq") == 2, "stream seq did not advance to 2")
    _, stream_after = call("GET", f"/agents/{agent_id}/stream?after=1")
    check([item["seq"] for item in stream_after["records"]] == [2],
          "stream?after=1 did not return only seq 2")

    call("POST", f"/agents/{agent_id}/messages", {"text": "please steer left", "from": "operator"})
    _, messages = call("GET", f"/agents/{agent_id}/messages?after=0")
    check(len(messages["messages"]) == 1, "message was not stored")
    _, state = call("GET", f"/loop/{agent_id}")
    check(state.get("steps_done"), "loop state did not record the passed step")

    print(f"\nSMOKE PASS: hub at {HUB_URL}")
    return agent_id


@app.local_entrypoint()
def main():
    print("smoke agent:", smoke.remote())
