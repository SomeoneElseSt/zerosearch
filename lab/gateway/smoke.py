"""Throwaway smoke test for zslab-gateway (app name `zslab-gateway-smoke`).

Run:  modal run lab/gateway/smoke.py
 - CPU preflight for a fake `lab-test-smoke` agent (one real dev tile).
 - a real GPU run attempt, which must be refused by the loop gate before any
   GPU is touched.
It only calls the deployed gateway; it never runs a GPU experiment.
"""

import json

import modal

app = modal.App("zslab-gateway-smoke")
data_volume = modal.Volume.from_name("cityzero-sf", create_if_missing=False, version=2)
runs_volume = modal.Volume.from_name("zerosearch-runs", create_if_missing=True, version=2)

RUN_PY = (
    "import json, pathlib\n"
    "out = pathlib.Path('out'); out.mkdir(exist_ok=True)\n"
    "(out / 'result.json').write_text(json.dumps({'ok': True}))\n"
    "print('smoke preflight ran')\n"
)


@app.function(
    image=modal.Image.debian_slim(python_version="3.12"),
    volumes={"/data": data_volume.with_mount_options(read_only=True),
             "/runs": runs_volume},
    secrets=[modal.Secret.from_name("zerosearch-token")],
    timeout=300,
)
def smoke() -> dict:
    import os
    import urllib.request
    from pathlib import Path

    tiles = json.loads(Path("/data/tiles/tiles.json").read_text())
    if isinstance(tiles, dict):
        tiles = tiles.get("tiles", list(tiles))
    tile = str(tiles[0]) if not isinstance(tiles[0], dict) else str(
        tiles[0].get("tile_id", tiles[0].get("id")))
    gateway = modal.Function.from_name("zslab-gateway", "run_experiment")

    # The loop gate needs a registered agent; register the fake one first.
    hub = modal.Function.from_name("zslab-hub", "api").get_web_url().rstrip("/")
    request = urllib.request.Request(
        f"{hub}/agents",
        data=json.dumps({"id": "lab-test-smoke", "role": "researcher"}).encode(),
        headers={"Content-Type": "application/json",
                 "X-Zerosearch-Token": os.environ.get("ZEROSEARCH_TOKEN", "")},
        method="POST",
    )
    registered = json.loads(urllib.request.urlopen(request, timeout=30).read())

    preflight = gateway.remote(
        agent_id="lab-test-smoke", exp_id="lab-test-smoke-preflight-1",
        gpu="cpu", tiles=[tile], timeout_s=60, cpu_preflight=True,
        files={"run.py": RUN_PY},
    )
    real = gateway.remote(
        agent_id="lab-test-smoke", exp_id="lab-test-smoke-run-1",
        gpu="L4", tiles=[tile], timeout_s=60, files={"run.py": RUN_PY},
    )
    not_lab = gateway.remote(
        agent_id="zero-test", exp_id="zero-test-1",
        gpu="cpu", tiles=[tile], timeout_s=60, files={"run.py": RUN_PY},
    )
    api = modal.Function.from_name("zslab-gateway", "api").get_web_url().rstrip("/")
    slots_request = urllib.request.Request(
        f"{api}/slots",
        headers={"X-Zerosearch-Token": os.environ.get("ZEROSEARCH_TOKEN", "")},
    )
    slots = json.loads(urllib.request.urlopen(slots_request, timeout=30).read())
    return {"tile": tile,
            "registered": registered.get("agent", {}).get("id"),
            "preflight": {k: preflight.get(k) for k in ("status", "outputs", "stdout_tail", "error")},
            "real_run": {k: real.get(k) for k in ("status", "error", "missing", "granted_gpu", "cost_usd")},
            "non_lab_agent": {k: not_lab.get(k) for k in ("status", "error")},
            "slots": slots}


@app.local_entrypoint()
def main():
    print(json.dumps(smoke.remote(), indent=2))
