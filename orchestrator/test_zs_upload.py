"""Offline checks for `zs experiment run` staging small experiment files.

Runs the real zs script against a stub gateway (no Modal) and checks the
payload: run.py and helper .py/.json files travel with the request so the
gateway can write them before the worker runs.

Run: cd orchestrator && python3 test_zs_upload.py
"""

import http.server
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
ZS = HERE / "zs"
AGENT = "L-w001"
EXP = f"{AGENT}-upload-v1"


def load_zs():
    """zs has no .py suffix: load it with a source-file loader."""
    loader = importlib.machinery.SourceFileLoader("zs_cli", str(ZS))
    spec = importlib.util.spec_from_loader("zs_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class StubGateway(http.server.BaseHTTPRequestHandler):
    bodies: list = []

    def log_message(self, *args):
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        StubGateway.bodies.append((self.path, body))
        self._send(200, {"call_id": "fc-test"})

    def do_GET(self):
        if self.path.startswith("/run/fc-test"):
            self._send(200, {"status": "ok"})
            return
        self._send(404, {"error": "not found"})


def check(name, condition, detail=""):
    print(f"{'ok  ' if condition else 'FAIL'} {name}" + ("" if condition else f" :: {detail}"))
    if not condition:
        raise SystemExit(1)


def main() -> int:
    zs = load_zs()
    with tempfile.TemporaryDirectory() as tmp:
        exp_dir = Path(tmp) / "runs" / AGENT / EXP
        (exp_dir / "lib").mkdir(parents=True)
        (exp_dir / "out").mkdir()
        (exp_dir / "run.py").write_text("print('run')\n")
        (exp_dir / "lib" / "helper.py").write_text("X = 1\n")
        (exp_dir / "cfg.json").write_text('{"k": 2}')
        (exp_dir / "out" / "cameras.json").write_text('{"big": "output"}')
        (exp_dir / "notes.txt").write_text("not staged")

        files = zs.experiment_files(exp_dir)
        check("stages run.py and helpers",
              sorted(files) == ["cfg.json", "lib/helper.py", "run.py"], sorted(files))
        check("skips out/ and non-source files",
              "out/cameras.json" not in files and "notes.txt" not in files, sorted(files))
        original_cap = zs.STAGED_MAX_BYTES
        zs.STAGED_MAX_BYTES = 8
        check("over the cap stages nothing", zs.experiment_files(exp_dir) == {})
        zs.STAGED_MAX_BYTES = original_cap

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubGateway)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        env = dict(os.environ, ZS_GATEWAY_URL=url, ZS_HUB_URL="", ZS_AGENT_ID=AGENT,
                   ZS_RUNS_DIR=str(Path(tmp) / "runs"), ZEROSEARCH_TOKEN="t")
        try:
            out = subprocess.run(
                [sys.executable, str(ZS), "experiment", "run", "--exp-id", EXP,
                 "--tiles", "tile-0097"],
                env=env, capture_output=True, text=True, timeout=180)
        finally:
            server.shutdown()
    check("zs experiment run succeeds", out.returncode == 0, out.stdout + out.stderr)
    check("one request to /run", [path for path, _ in StubGateway.bodies] == ["/run"],
          StubGateway.bodies)
    body = StubGateway.bodies[0][1]
    check("request carries the experiment files",
          sorted((body.get("files") or {})) == ["cfg.json", "lib/helper.py", "run.py"],
          body.get("files"))
    check("run.py content is exact", body["files"]["run.py"] == "print('run')\n",
          body["files"].get("run.py"))
    print("all zs upload checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
