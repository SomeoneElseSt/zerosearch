"""Local dev server for the lab UI: serves lab/web/static and forwards /api/* to the
deployed zslab-web proxy (which injects the hub token server-side, so no secret is
needed or read locally).

    python3 lab/web/dev.py            # http://localhost:8322
"""

import http.server
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

PORT = int(os.environ.get("PORT", "8322"))
UPSTREAM = os.environ.get("ZSLAB_WEB_URL", "https://stiven-martinez--zslab-web-web.us-east.modal.run")
STATIC_DIR = Path(__file__).parent / "static"
UPSTREAM_TIMEOUT_S = 20


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        if "/api/" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)

    def do_GET(self):
        if self.path.startswith("/api/"):
            self.forward("GET", None)
            return
        super().do_GET()

    def do_POST(self):
        if not self.path.startswith("/api/"):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        self.forward("POST", self.rfile.read(length))

    def forward(self, method: str, body: bytes | None):
        request = urllib.request.Request(UPSTREAM + self.path, data=body, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S) as response:
                status, payload = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, payload = error.code, error.read()
        except (urllib.error.URLError, TimeoutError) as error:
            status, payload = 502, f'{{"error": "upstream: {error}"}}'.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    print(f"lab UI on http://localhost:{PORT} (api -> {UPSTREAM})", file=sys.stderr)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
