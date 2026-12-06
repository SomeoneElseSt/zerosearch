"""zerosearch-frontend — Modal app serving the ARTEX-style live UI.

- Static UI from ./static mounted at /assets (served at /).
- /api/<path> proxies GET to the hub (<HUB_URL>/<path>) injecting
  X-Zerosearch-Token server-side so the secret never reaches the browser.
- With no hub configured the UI falls back to static/fixture.json.

Run locally:   uv run --with modal,fastapi[standard],httpx uvicorn app:local --port 8321
Dev server:    uv run --with modal modal serve app.py
Deploy:        uv run --with modal modal deploy app.py
"""
import os
from pathlib import Path

import modal

app = modal.App("zerosearch-frontend")

STATIC_DIR = Path(__file__).parent / "static"

web_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi[standard]==0.115.8", "httpx==0.28.1")
    .add_local_dir(STATIC_DIR, remote_path="/assets")
)

# hub web URL (see hub/README.md). Env ZEROSEARCH_HUB_URL overrides.
HUB_URL = os.environ.get(
    "ZEROSEARCH_HUB_URL",
    "https://stiven-martinez--zerosearch-hub-api.us-east.modal.run",
)
BILLING_CACHE_S = 120
TOKEN_ENV_KEYS =("ZEROSEARCH_TOKEN", "ZEROSEARCH_HUB_TOKEN", "HUB_TOKEN", "ZS_TOKEN")


def find_token() -> str:
    for k in TOKEN_ENV_KEYS:
        if os.environ.get(k):
            return os.environ[k]
    for k, v in os.environ.items():
        if "ZEROSEARCH" in k.upper() and ("TOKEN" in k.upper() or "AUTH" in k.upper()) and v:
            return v
    return ""


def make_app(assets_dir: str):
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import Response
    from fastapi.staticfiles import StaticFiles

    hub_url = os.environ.get("ZEROSEARCH_HUB_URL") or HUB_URL
    hub_url = hub_url.rstrip("/")
    token = find_token()
    web_app = FastAPI()
    client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)

    @web_app.get("/api/health")
    async def health():
        return {"ok": True, "hub": bool(hub_url), "auth": bool(token)}

    billing_cache: dict = {}

    @web_app.get("/api/billing")
    async def billing(since: str):
        """Real Modal spend since an ISO time (hour granularity), by app/endpoint. Cached 2 min."""
        import asyncio, datetime as dt, time
        hit = billing_cache.get(since)
        if hit and time.time() - hit[0] < BILLING_CACHE_S:
            return hit[1]
        start = dt.datetime.fromisoformat(since.replace("Z", "+00:00")).replace(minute=0, second=0, microsecond=0)
        end = dt.datetime.now(dt.timezone.utc)
        rows = await asyncio.to_thread(lambda: modal.Workspace.from_context().billing.report(start=start, end=end, resolution="h"))
        by_item: dict[str, float] = {}
        for r in rows:
            key = r.description or r.object_id
            by_item[key] = by_item.get(key, 0.0) + float(r.cost)
        body = {"total_usd": round(sum(by_item.values()), 2), "since": start.isoformat(),
                "by_item": dict(sorted(((k, round(v, 2)) for k, v in by_item.items()), key=lambda kv: -kv[1]))}
        billing_cache[since] = (time.time(), body)
        return body

    @web_app.api_route("/api/{path:path}", methods=["GET"])
    async def proxy(path: str, request: Request):
        if not hub_url:
            return Response("hub not configured", status_code=503)
        headers = {"X-Zerosearch-Token": token} if token else {}
        resp = await client.get(f"{hub_url}/{path}", params=dict(request.query_params), headers=headers)
        return Response(
            resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json").split(";")[0],
        )

    web_app.mount("/", StaticFiles(directory=assets_dir, html=True), name="static")
    return web_app


# Local dev: `uvicorn app:local` (asset dir = ./static; absent in container).
try:
    local = make_app(str(STATIC_DIR)) if STATIC_DIR.exists() else None
except ImportError:  # fastapi/httpx absent locally during `modal deploy`
    local = None


@app.function(
    image=web_image,
    min_containers=1,
    scaledown_window=300,
    secrets=[modal.Secret.from_name("zerosearch-token")],
    env={"ZEROSEARCH_HUB_URL": os.environ.get("ZEROSEARCH_HUB_URL", HUB_URL)},
)
@modal.concurrent(max_inputs=200)
@modal.asgi_app()
def web():
    return make_app("/assets")
