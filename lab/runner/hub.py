"""Lab hub HTTP client for the runner (stdlib only).

The runner is the only component that both writes agent streams and reads the
task graph, so everything it needs from `zslab-hub` lives here: one `request`
method plus thin named wrappers.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

REQUEST_TIMEOUT = 30


class Hub:
    def __init__(self, base_url: str, token: str):
        self.base = (base_url or "").rstrip("/")
        self.token = token
        self.available = bool(self.base)

    def request(self, method: str, path: str, body=None, params: dict | None = None):
        """(status, decoded body). status 0 means the hub could not be reached."""
        if not self.available:
            return 0, {"error": "no hub url"}
        url = self.base + path
        if params:
            query = {k: v for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            url, data=data, method=method,
            headers={"X-Zerosearch-Token": self.token,
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                payload = response.read()
                return response.status, json.loads(payload) if payload else {}
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {"error": text[:500]}
            return error.code, parsed
        except Exception as error:
            return 0, {"error": f"{type(error).__name__}: {error}"}

    # ---- agents ---------------------------------------------------------

    def register_agent(self, agent_id: str, role: str, task_id: str | None):
        return self.request("POST", "/agents", {
            "id": agent_id, "role": role, "task_id": task_id})

    def set_status(self, agent_id: str, status: str):
        return self.request("POST", f"/agents/{agent_id}/status", {"status": status})

    def agents(self) -> list:
        status, body = self.request("GET", "/agents")
        if status != 200:
            return []
        return body if isinstance(body, list) else body.get("agents", [])

    # ---- tasks ----------------------------------------------------------

    def tasks(self) -> list:
        status, body = self.request("GET", "/tasks")
        if status != 200:
            return []
        return body if isinstance(body, list) else body.get("tasks", [])

    def task(self, task_id: str) -> dict:
        status, body = self.request("GET", f"/tasks/{task_id}")
        return body if status == 200 else {}

    def claim_task(self, task_id: str, agent_id: str):
        return self.request("POST", f"/tasks/{task_id}/claim", {"agent_id": agent_id})

    # ---- streams and operator messages ----------------------------------

    def post_stream(self, agent_id: str, records: list) -> bool:
        status, _ = self.request("POST", f"/agents/{agent_id}/stream", records)
        return status == 200

    def messages(self, agent_id: str, after: int) -> dict:
        status, body = self.request(
            "GET", f"/agents/{agent_id}/messages", params={"after": after})
        return body if status == 200 else {}

    def loop_state(self, agent_id: str) -> dict:
        status, body = self.request("GET", f"/loop/{agent_id}")
        return body if status == 200 else {}
