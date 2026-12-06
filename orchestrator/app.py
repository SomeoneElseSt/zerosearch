"""Modal app for the zerosearch orchestrator.

    uv run --with modal modal deploy app.py        # deploy zerosearch-orchestrator
    uv run run.py start --population 2 --dry-run   # spawn a detached run

The orchestrator function stays connected to each agent Sandbox's stdin/stdout
for its whole life, which is why the population loop itself lives on Modal.
"""

import sys
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parent.parent
REPO_MOUNT = "/opt/zs_repo"
RUNS_VOLUME = "zerosearch-runs"

app = modal.App("zerosearch-orchestrator")

orchestrator_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("modal")
    .add_local_dir(ROOT / "sandbox", f"{REPO_MOUNT}/sandbox")
    .add_local_dir(ROOT / "orchestrator", f"{REPO_MOUNT}/orchestrator")
    .add_local_dir(ROOT / "skills", f"{REPO_MOUNT}/skills")
    .add_local_file(ROOT / "PROBLEM.md", f"{REPO_MOUNT}/PROBLEM.md")
    .add_local_file(ROOT / "ARCH.md", f"{REPO_MOUNT}/ARCH.md")
)


@app.function(
    image=orchestrator_image,
    timeout=86400,
    cpu=2.0,
    memory=4096,
    secrets=[
        modal.Secret.from_name("pi-modal-proxy-token"),
        modal.Secret.from_name("zerosearch-token"),
        modal.Secret.from_name("subq-api"),
    ],
    volumes={"/runs": modal.Volume.from_name(RUNS_VOLUME, create_if_missing=True)},
)
def run_orchestrator(config: dict) -> int:
    sys.path.insert(0, f"{REPO_MOUNT}/orchestrator")
    if config.get("mode") == "director":
        import director

        return director.DirectorOrchestrator(config).run()
    from core import Orchestrator

    return Orchestrator(config).run()
