"""zslab-web — the lab web UI (chat per agent, loop checklist, findings board, task graph).

- Static UI from ./static mounted at / (index.html, app.js, style.css).
- /api/<path> proxies GET/POST to the lab hub, injecting X-Zerosearch-Token
  server-side so the browser never holds the token.
- /api/health reports whether the hub URL and the token are configured.

Hub URL comes from env ZSLAB_HUB_URL (defaults to the deployed zslab-hub URL).
Deploy:  uv run --with modal modal deploy app.py
Local:   ZSLAB_HUB_URL=... uv run --with fastapi[standard],httpx uvicorn app:local --port 8322
"""
import os
from pathlib import Path

import modal

STATIC_DIR = Path(__file__).parent / "static"

# The lab hub's web URL (see lab/hub/STATUS.md). Env ZSLAB_HUB_URL overrides.
DEFAULT_HUB_URL = "https://stiven-martinez--zslab-hub-api.us-east.modal.run"
HUB_URL = os.environ.get("ZSLAB_HUB_URL", DEFAULT_HUB_URL).rstrip("/")

TOKEN_ENV_KEYS = ("ZEROSEARCH_TOKEN", "ZEROSEARCH_HUB_TOKEN", "HUB_TOKEN", "ZS_TOKEN")

app = modal.App("zslab-web")

web_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi[standard]==0.115.8", "httpx==0.28.1")
    .add_local_dir(STATIC_DIR, remote_path="/assets")
)


def find_token() -> str:
    for key in TOKEN_ENV_KEYS:
        if os.environ.get(key):
            return os.environ[key]
    for key, value in os.environ.items():
        upper = key.upper()
        if "ZEROSEARCH" in upper and ("TOKEN" in upper or "AUTH" in upper) and value:
            return value
    return ""


def make_app(assets_dir: str):
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import Response
    from fastapi.staticfiles import StaticFiles

    hub_url = (os.environ.get("ZSLAB_HUB_URL") or HUB_URL).rstrip("/")
    token = find_token()
    web_app = FastAPI()
    client = httpx.AsyncClient(timeout=60.0, follow_redirects=True)

    @web_app.get("/api/health")
    async def health():
        return {"ok": True, "hub": bool(hub_url), "auth": bool(token)}

    @web_app.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def proxy(path: str, request: Request):
        if not hub_url:
            return Response(
                '{"error":"lab hub url not configured"}',
                status_code=503,
                media_type="application/json",
            )
        headers = {}
        if token:
            headers["X-Zerosearch-Token"] = token
        body = await request.body()
        if body:
            headers["content-type"] = request.headers.get("content-type", "application/json")
        upstream = await client.request(
            request.method,
            f"{hub_url}/{path}",
            params=dict(request.query_params),
            headers=headers,
            content=body,
        )
        media_type = upstream.headers.get("content-type", "application/json").split(";")[0]
        return Response(upstream.content, status_code=upstream.status_code, media_type=media_type)

    web_app.mount("/", StaticFiles(directory=assets_dir, html=True), name="static")
    return web_app


def build_local():
    import importlib.util

    if not STATIC_DIR.exists():
        return None
    if importlib.util.find_spec("fastapi") is None or importlib.util.find_spec("httpx") is None:
        return None
    return make_app(str(STATIC_DIR))


local = build_local()


@app.function(
    image=web_image,
    min_containers=0,
    scaledown_window=300,
    secrets=[modal.Secret.from_name("zerosearch-token")],
    env={"ZSLAB_HUB_URL": HUB_URL},
)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def web():
    return make_app("/assets")
