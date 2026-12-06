"""Modal app `zslab-runner`: one long-running function per lab launch.

    uv run --with modal modal deploy lab/runner/app.py
    uv run --with modal lab/runner/launch.py start --population 1 --hours 0.5

The function keeps a director and up to `population` researchers alive in CPU
Sandboxes, streams their Pi records to the lab hub and schedules researchers
from the hub's task graph. The GPU work happens elsewhere (zslab-gateway).
"""

import os
import sys
import time
from pathlib import Path

import modal

LAB = Path(__file__).resolve().parent.parent
ROOT = LAB.parent
for candidate in (str(LAB / "runner"), "/opt/zslab/runner"):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

APP_NAME = "zslab-runner"
FUNCTION_NAME = "run_launch"
RUNS_VOLUME = "zerosearch-runs"
ZSLAB_VOLUME = "zslab"
DATA_VOLUME = "cityzero-sf"

# Copied from sandbox/pi_sandbox.py so this app does not import the live sandbox
# package (which drags in its own agent extensions and paths).
PI_VERSION = "1.8.0"
NODE_IMAGE = "node:24-bookworm-slim"
PYTHON_VERSION = "3.12"
WORKSPACE_DIR = "/workspace"
WORKER_DIR = "/opt/pi/worker"
WORKER_PIP_PACKAGES = ("numpy==2.5.5", "scipy==1.18.1", "pillow==13.0.0",
                       "matplotlib==3.11.2")
TORCH_CPU_INDEX_URL = "https://download.pytorch.org/whl/cpu"
TORCH_CPU_PACKAGES = ("torch==2.7.1", "torchvision==0.22.1")
PERPLEXITY_MCP_PACKAGE = "@perplexity-ai/mcp-server"

app = modal.App(APP_NAME)


def build_image() -> modal.Image:
    image = (
        modal.Image.from_registry(NODE_IMAGE, add_python=PYTHON_VERSION)
        .apt_install("bash", "ca-certificates", "curl", "git", "procps", "ripgrep")
        .run_commands(
            f"npm install -g --ignore-scripts @earendil-works/pi-coding-agent@{PI_VERSION}")
        .run_commands(f"npm install -g {PERPLEXITY_MCP_PACKAGE}")
        .uv_pip_install(*WORKER_PIP_PACKAGES)
        .uv_pip_install(*TORCH_CPU_PACKAGES, index_url=TORCH_CPU_INDEX_URL)
        .env({"PI_OFFLINE": "1"})
        .workdir(WORKSPACE_DIR)
    )
    if (ROOT / "sandbox" / "worker").is_dir():
        image = image.add_local_dir(ROOT / "sandbox" / "worker", WORKER_DIR, copy=True)
    image = image.add_local_dir(LAB / "runner", "/opt/zslab/runner", copy=True)
    for name in ("agent", "loop", "zs", "problems"):
        if (LAB / name).is_dir():
            image = image.add_local_dir(LAB / name, f"/opt/zslab/{name}", copy=True)
    if (ROOT / "PROBLEM.md").exists():
        image = image.add_local_file(ROOT / "PROBLEM.md", "/opt/zslab/PROBLEM.md", copy=True)
    return image


IMAGE = build_image()


def secret_list() -> list:
    names = ["pi-modal-proxy-token", "zerosearch-token", "subq-api", "perplexity-api"]
    secrets = []
    for name in names:
        try:
            secrets.append(modal.Secret.from_name(name))
        except Exception:
            print(f"secret {name} missing", flush=True)
    return secrets


def make_log(launch_id: str):
    path = Path("/zslab/logs") / f"{launch_id}.log"

    def log(message: str) -> None:
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}"
        print(line, flush=True)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    return log


@app.function(
    image=IMAGE,
    timeout=86400,
    cpu=2.0,
    memory=4096,
    secrets=secret_list(),
    volumes={
        "/runs": modal.Volume.from_name(RUNS_VOLUME, create_if_missing=True),
        "/zslab": modal.Volume.from_name(ZSLAB_VOLUME, create_if_missing=True),
        "/data": modal.Volume.from_name(DATA_VOLUME).read_only(),
    },
)
def run_launch(config: dict) -> int:
    import hub
    import runner

    log = make_log(config["launch_id"])
    client = hub.Hub(config.get("hub_url", ""), os.environ.get("ZEROSEARCH_TOKEN", ""))
    return runner.Launch(config, IMAGE, client, log).run()


@app.local_entrypoint()
def main(launch_id: str = "", population: int = 1, hours: float = 2,
         model: str = "", hub_url: str = "", gateway_url: str = "") -> None:
    import secrets

    config = {
        "launch_id": launch_id or f"lab-{secrets.token_hex(3)}",
        "population": population, "hours": hours, "model": model,
        "hub_url": hub_url or os.environ.get("ZS_HUB_URL", ""),
        "gateway_url": gateway_url or os.environ.get("ZS_GATEWAY_URL", ""),
        "feed_url": os.environ.get("ZS_FEED_URL", ""),
    }
    print(run_launch.remote(config))
