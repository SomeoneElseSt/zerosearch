"""Offline test for `zs runs ls/get` against a stub hub (no Modal, no network).

Run: cd orchestrator && python3 test_zs_runs.py
"""

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ZS = HERE / "zs"
AGENT = "L-w001"
EXP = f"{AGENT}-trial-v1"
FILES = {
    "out/metrics.json": '{"registered": 169, "psnr": 18.2}\n',
    "out/cameras.json": '{"a.jpg": {"qvec": [1, 0, 0, 0]}}\n',
}


class StubHub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type="application/json"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == f"/runs/{AGENT}/{EXP}/files":
            subdir = urllib.parse.parse_qs(parsed.query).get("subdir", [""])[0]
            files = sorted(f for f in FILES if f.startswith(subdir))
            self._send(200, json.dumps({"files": files}))
            return
        if parsed.path == f"/runs/{AGENT}/{EXP}/file":
            path = urllib.parse.parse_qs(parsed.query).get("path", [""])[0]
            if path in FILES:
                self._send(200, FILES[path], "text/plain")
                return
        self._send(404, json.dumps({"error": "not found"}))


def zs(server_url: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, ZS_HUB_URL=server_url, ZS_AGENT_ID=AGENT,
               ZEROSEARCH_TOKEN="test-token", ZS_GATEWAY_URL="")
    return subprocess.run([sys.executable, str(ZS), *args], env=env,
                          capture_output=True, text=True, timeout=120)


def check(name, condition, detail=""):
    print(f"{'ok  ' if condition else 'FAIL'} {name}" + ("" if condition else f" :: {detail}"))
    if not condition:
        raise SystemExit(1)


def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        out = zs(url, "runs", "ls", "--agent", AGENT, "--exp", EXP)
        check("zs runs ls lists the run's files",
              out.returncode == 0 and "out/metrics.json" in out.stdout
              and "out/cameras.json" in out.stdout, out.stdout + out.stderr)

        out = zs(url, "runs", "ls", "--agent", AGENT, "--exp", EXP, "--subdir", "out")
        check("zs runs ls --subdir filters", out.returncode == 0 and "out/metrics.json" in out.stdout,
              out.stdout + out.stderr)

        out = zs(url, "runs", "get", "--agent", AGENT, "--exp", EXP, "--path", "out/metrics.json")
        check("zs runs get prints the file",
              out.returncode == 0 and json.loads(out.stdout)["registered"] == 169,
              out.stdout + out.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "saved" / "metrics.json"
            out = zs(url, "runs", "get", "--agent", AGENT, "--exp", EXP,
                     "--path", "out/metrics.json", "-o", str(target))
            check("zs runs get -o saves the file",
                  out.returncode == 0 and target.read_text() == FILES["out/metrics.json"],
                  out.stdout + out.stderr)

        out = zs(url, "runs", "get", "--agent", AGENT, "--exp", EXP, "--path", "out/missing.json")
        check("missing file exits 1", out.returncode == 1, out.stdout + out.stderr)

        for bad in ("../secret", "/etc/passwd", "out/./x"):
            out = zs(url, "runs", "get", "--agent", AGENT, "--exp", EXP, "--path", bad)
            check(f"traversal path {bad!r} refused",
                  out.returncode == 1 and "bad path" in out.stdout, out.stdout + out.stderr)

        out = zs(url, "runs", "ls", "--agent", "../x", "--exp", EXP)
        check("bad agent id refused", out.returncode == 1, out.stdout + out.stderr)
    finally:
        server.shutdown()
    print("all zs runs checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
