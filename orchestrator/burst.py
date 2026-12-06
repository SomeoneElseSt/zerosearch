"""Hammer the Modal shared endpoint to force 429s. Runs inside the sandbox."""

import concurrent.futures
import json
import os
import time
import urllib.request

MODEL = os.environ.get("BURST_MODEL", "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct")
URL = "https://inference.us-west.modal.direct/v1/chat/completions"
KEY = f"{os.environ['MODAL_PROXY_TOKEN_ID']}.{os.environ['MODAL_PROXY_TOKEN_SECRET']}"
CALLS_PER_WORKER = 6
WORKERS = 40


def call(_):
    hits = 0
    for _ in range(CALLS_PER_WORKER):
        body = json.dumps({"model": MODEL, "max_tokens": 4,
                           "messages": [{"role": "user", "content": "say ok"}]}).encode()
        req = urllib.request.Request(URL, data=body, headers={
            "Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:
            if "429" in str(e):
                hits += 1
    return hits


with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
    print("429s:", sum(pool.map(call, range(WORKERS))), flush=True)
