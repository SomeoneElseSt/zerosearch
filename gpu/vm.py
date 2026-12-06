"""Runs inside a CPU Sandbox (the agent "VM"): request an experiment and print the result as JSON.

    python vm.py gateway <gateway-url> <gpu>   # proxy token only (recommended)
    python vm.py sdk <gpu>                     # Modal API token, calls the Function directly
    python vm.py no-credentials                # shows what a bare Sandbox may do
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

APP_NAME = "zerosearch-gpu-probe"
PROBE_FUNCTION = "probe"
RESULT_TIMEOUT_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 60
POLL_SECONDS = 1


def request_json(url: str, method: str) -> tuple[int, dict]:
    headers = {"Modal-Key": os.environ["GATEWAY_KEY"], "Modal-Secret": os.environ["GATEWAY_SECRET"]}
    request = urllib.request.Request(url, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return response.status, json.load(response)


def via_gateway(base_url: str, gpu: str) -> dict:
    query = urllib.parse.urlencode({"gpu": gpu, "note": "sandbox-via-gateway"})
    _, submitted = request_json(f"{base_url}/experiments?{query}", "POST")
    deadline = time.time() + RESULT_TIMEOUT_SECONDS
    while time.time() < deadline:
        status, body = request_json(f"{base_url}/experiments/{submitted['call_id']}", "GET")
        if status == 200:
            return {"call_id": submitted["call_id"], "result": body}
        time.sleep(POLL_SECONDS)
    return {"call_id": submitted["call_id"], "error": "timed out"}


def via_sdk(gpu: str) -> dict:
    import modal

    # Inside Modal containers MODAL_TOKEN_ID/SECRET are ignored, so the client is built explicitly.
    client = modal.Client.from_credentials(os.environ["GPU_TOKEN_ID"], os.environ["GPU_TOKEN_SECRET"])
    probe = modal.Function.from_name(APP_NAME, PROBE_FUNCTION, client=client)
    if gpu != "cpu":
        probe = probe.with_options(gpu=gpu)
    call = probe.spawn(gpu, "sandbox-via-sdk")
    return {"call_id": call.object_id, "result": call.get(timeout=RESULT_TIMEOUT_SECONDS)}


def without_credentials() -> dict:
    import modal

    try:
        result = modal.Function.from_name(APP_NAME, PROBE_FUNCTION).remote("cpu", "sandbox-no-credentials")
    except Exception as error:  # the error type is the finding
        return {"allowed": False, "error": f"{type(error).__name__}: {error}"[:300]}
    return {"allowed": True, "result": result}


def main() -> int:
    mode, *arguments = sys.argv[1:]
    handlers = {"gateway": via_gateway, "sdk": via_sdk, "no-credentials": without_credentials}
    if mode not in handlers:
        print(f"unknown mode {mode}", file=sys.stderr)
        return 1
    started = time.time()
    output = handlers[mode](*arguments)
    print(json.dumps({"mode": mode, "seconds": round(time.time() - started, 2), **output}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
