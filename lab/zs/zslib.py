"""Shared helpers for the lab `zs` CLI: config, hub requests, output.

Config: /opt/zslab/config.json (override with ZSLAB_CONFIG), shape
{hub_url, gateway_url, feed_url, agent_id, role, task_id}.
Token: env ZEROSEARCH_TOKEN, sent as X-Zerosearch-Token.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

CONFIG_PATH = "/opt/zslab/config.json"
REQUEST_TIMEOUT_S = 30


def load_config() -> dict:
    path = os.environ.get("ZSLAB_CONFIG", CONFIG_PATH)
    if not os.path.exists(path):
        return {}
    with open(path) as handle:
        return json.load(handle)


CONFIG = load_config()

HUB = str(CONFIG.get("hub_url") or os.environ.get("ZS_HUB_URL") or "").rstrip("/")
GATEWAY = str(CONFIG.get("gateway_url") or os.environ.get("ZS_GATEWAY_URL") or "").rstrip("/")
FEED = str(CONFIG.get("feed_url") or os.environ.get("ZS_FEED_URL") or "").rstrip("/")
KAGGLE = str(CONFIG.get("kaggle_url") or os.environ.get("ZS_KAGGLE_URL") or "").rstrip("/")
AGENT_ID = str(CONFIG.get("agent_id") or os.environ.get("ZS_AGENT_ID") or "")
ROLE = str(CONFIG.get("role") or "")
TASK_ID = str(CONFIG.get("task_id") or "")
PROBLEM = str(CONFIG.get("problem") or os.environ.get("ZS_PROBLEM") or "")
TOKEN = os.environ.get("ZEROSEARCH_TOKEN", "")


def request_json(url: str, method: str = "GET", body: dict | None = None,
                 auth: bool = True) -> tuple[int, object]:
    headers = {"Content-Type": "application/json"}
    if auth and TOKEN:
        headers["X-Zerosearch-Token"] = TOKEN
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(text)
        except ValueError:
            return error.code, {"error": text[:500]}
    except Exception as error:  # network unreachable: fail soft so the agent keeps working
        return 0, {"error": f"{type(error).__name__}: {error}"}


def hub(method: str, path: str, body: dict | None = None,
        params: dict | None = None) -> tuple[int, object]:
    if not HUB:
        return 0, {"error": "hub_url is not configured in /opt/zslab/config.json"}
    if not TOKEN:
        return 0, {"error": "ZEROSEARCH_TOKEN is not set"}
    url = HUB + path
    if params:
        clean = {key: value for key, value in params.items() if value not in (None, "")}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    return request_json(url, method, body)


def emit(payload) -> None:
    print(json.dumps(payload, indent=2))


def show(status: int, payload) -> int:
    emit(payload)
    return 0 if status == 200 else 1


def fail(message: str) -> int:
    print(json.dumps({"error": message}))
    return 1
