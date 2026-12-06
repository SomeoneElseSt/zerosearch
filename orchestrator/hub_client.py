"""Minimal hub client used by the orchestrator function (stdlib only)."""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

REQUEST_TIMEOUT = 30


class Hub:
    def __init__(self, base_url: str, token: str):
        self.base = base_url.rstrip("/")
        self.token = token
        self.available = bool(self.base)

    @classmethod
    def from_env(cls) -> "Hub":
        return cls(
            os.environ.get("ZS_HUB_URL", ""),
            os.environ.get("ZEROSEARCH_TOKEN", ""),
        )

    def _request(self, path: str, method: str = "GET", body: dict | None = None,
                 params: dict | None = None) -> tuple[int, dict]:
        if not self.available:
            return 0, {"error": "no hub url"}
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            url, data=data, method=method,
            headers={"X-Zerosearch-Token": self.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                payload = response.read()
                return response.status, json.loads(payload) if payload else {}
        except urllib.error.HTTPError as error:
            return error.code, {"error": error.read().decode()[:500]}
        except Exception as error:
            return 0, {"error": f"{type(error).__name__}: {error}"}

    def event(self, kind: str, agent_id: str = "orchestrator", parent_id: str | None = None,
              payload: dict | None = None, gpu_type: str | None = None, gpu_count: int = 0,
              cost_usd: float = 0.0) -> bool:
        status, _ = self._request("/events", "POST", {
            "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "agent_id": agent_id, "parent_id": parent_id, "kind": kind,
            "gpu_type": gpu_type, "gpu_count": gpu_count, "cost_usd": cost_usd,
            "payload": payload or {},
        })
        return status == 200

    def events(self, kind: str | None = None, agent_id: str | None = None,
               limit: int = 50, since: str | None = None) -> list:
        status, body = self._request("/events", params={
            "kind": kind, "agent_id": agent_id, "limit": limit, "since": since})
        if status != 200:
            return []
        return body.get("events", [])

    def killswitch(self) -> bool:
        status, body = self._request("/killswitch")
        return status == 200 and bool(body.get("on"))

    def set_killswitch(self, on: bool) -> bool:
        status, _ = self._request("/killswitch", "POST",
                                  {"on": on, "agent_id": "orchestrator"})
        return status == 200

    def leaderboard(self) -> list:
        status, body = self._request("/leaderboard")
        if status != 200:
            return []
        return body if isinstance(body, list) else body.get("candidates", [])

    def agents(self) -> list:
        status, body = self._request("/agents")
        if status != 200:
            return []
        return body if isinstance(body, list) else body.get("agents", [])

    def archive_search(self, query: str) -> list:
        status, body = self._request("/archive/search", params={"q": query})
        if status != 200:
            return []
        return body if isinstance(body, list) else body.get("results", [])

    def archive_post(self, agent_id: str, title: str, summary: str, tags: list[str]) -> bool:
        status, _ = self._request("/archive", "POST", {
            "agent_id": agent_id, "title": title, "summary": summary, "tags": tags})
        return status == 200

    def budget(self, agent_id: str) -> dict:
        status, body = self._request(f"/budget/{agent_id}")
        return body if status == 200 else {"spent": 0.0, "cap": 30.0}
