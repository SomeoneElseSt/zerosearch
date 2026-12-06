"""Image and launch helpers for running the Pi coding agent in a Modal Sandbox."""

import json
from pathlib import Path

import modal

APP_NAME = "zerosearch-pi-sandbox"
PI_VERSION = "1.8.0"
NODE_IMAGE = "node:24-bookworm-slim"
PYTHON_VERSION = "3.12"
SANDBOX_TIMEOUT_SECONDS = 30 * 60
SANDBOX_CPU = 1.0
SANDBOX_MEMORY_MIB = 2048
COMMAND_TIMEOUT_SECONDS = 180

PROXY_SECRET_NAME = "pi-modal-proxy-token"
INFERENCE_BASE_URL = "https://inference.us-west.modal.direct/v1"
PROVIDER_ID = "modal"

AGENT_DIR = "/root/.pi/agent"
RUNNER_PATH = "/opt/pi/rpc_agent.py"
WORKSPACE_DIR = "/workspace"
LOCAL_DIR = Path(__file__).parent

# Worker tooling baked into the Pi image (docs + helpers at WORKER_DIR).
# Packages match the GPU image pins (image/base.py) so worker analysis and
# experiment code agree on versions. CPU deps only: torch/colmap/gsplat live
# in the GPU execution image, never here.
WORKER_DIR = "/opt/pi/worker"
WORKER_PIP_PACKAGES = (
    "numpy==2.5.5",
    "scipy==1.18.1",
    "pillow==13.0.0",
    "matplotlib==3.11.2",
)
# CPU torch: workers can import, compile and run tiny CPU smoke tests locally
# instead of spending a GPU round-trip on every check. GPU-only libs (gsplat
# CUDA kernels, colmap GPU SIFT) stay in the gateway image. Same torch version
# as the GPU image (image/base.py), from the CPU wheel index (much smaller).
TORCH_CPU_INDEX_URL = "https://download.pytorch.org/whl/cpu"
TORCH_CPU_PACKAGES = ("torch==2.7.1", "torchvision==0.22.1")


PERPLEXITY_MCP_PACKAGE = "@perplexity-ai/mcp-server"
# Key resolves from Secret `perplexity-api` (env PERPLEXITY_API_KEY) when Pi starts the server.
PERPLEXITY_MCP = {"mcpServers": {"perplexity": {
    "command": "npx", "args": ["--no-install", PERPLEXITY_MCP_PACKAGE],
    "env": {"PERPLEXITY_API_KEY": "${PERPLEXITY_API_KEY}"}}}}


def build_image() -> modal.Image:
    return (
        modal.Image.from_registry(NODE_IMAGE, add_python=PYTHON_VERSION)
        .apt_install("bash", "ca-certificates", "curl", "git", "procps", "ripgrep")
        .run_commands(f"npm install -g --ignore-scripts @earendil-works/pi-coding-agent@{PI_VERSION}")
        .run_commands(f"npm install -g {PERPLEXITY_MCP_PACKAGE}")
        .uv_pip_install(*WORKER_PIP_PACKAGES)
        .uv_pip_install(*TORCH_CPU_PACKAGES, index_url=TORCH_CPU_INDEX_URL)
        .env({"PI_OFFLINE": "1"})
        .workdir(WORKSPACE_DIR)
        .add_local_dir(LOCAL_DIR / "agent", AGENT_DIR, copy=True)
        .add_local_dir(LOCAL_DIR / "worker", WORKER_DIR, copy=True)
        .add_local_file(LOCAL_DIR / "rpc_agent.py", RUNNER_PATH, copy=True)
    )


def pi_config_files(model_id: str) -> dict[str, str]:
    """models.json and settings.json for a Modal Shared Endpoint. `model_id` is the endpoint hostname."""
    providers = {
        PROVIDER_ID: {
            "baseUrl": INFERENCE_BASE_URL,
            "api": "openai-completions",
            # Resolved by Pi at request time from the Modal Secret; no key is written to disk.
            "apiKey": "${MODAL_PROXY_TOKEN_ID}.${MODAL_PROXY_TOKEN_SECRET}",
            "compat": {"supportsDeveloperRole": False, "supportsStore": False},
            "models": [
                {
                    "id": model_id,
                    "name": "DeepSeek V4.1 Flash 1017 (Modal Shared)",
                    "reasoning": True,
                    "input": ["text", "image"],
                    "contextWindow": 1048576,
                    "maxTokens": 32768,
                    "cost": {"input": 0.25, "output": 1.0, "cacheRead": 0.005, "cacheWrite": 0},
                }
            ],
        }
    }
    # Overflow provider for rate-limit failover (driver.py switches to it on 429s).
    # Key resolves from Secret `subq-api` (env SUBQ_API_KEY) at request time.
    subq_file = LOCAL_DIR / "subq_provider.json"
    if subq_file.exists():
        providers.update(json.loads(subq_file.read_text()))
    models = {"providers": providers}
    settings = {
        "defaultProvider": PROVIDER_ID,
        "defaultModel": model_id,
        "defaultProjectTrust": "never",
        "enableAnalytics": False,
        "enableInstallTelemetry": False,
    }
    return {
        f"{AGENT_DIR}/models.json": json.dumps(models, indent=2),
        f"{AGENT_DIR}/settings.json": json.dumps(settings, indent=2),
        f"{AGENT_DIR}/mcp.json": json.dumps(PERPLEXITY_MCP, indent=2),
    }


def create_sandbox(
    app: modal.App,
    image: modal.Image,
    volumes: dict[str, modal.Volume] | None = None,
    model_id: str | None = None,
    timeout: int = SANDBOX_TIMEOUT_SECONDS,
) -> modal.Sandbox:
    """Create a CPU Sandbox. Without `model_id` no credential is attached and no model is configured."""
    secrets = [] if model_id is None else [modal.Secret.from_name(PROXY_SECRET_NAME)]
    sandbox = modal.Sandbox.create(
        app=app,
        image=image,
        timeout=timeout,
        cpu=SANDBOX_CPU,
        memory=SANDBOX_MEMORY_MIB,
        secrets=secrets,
        volumes=volumes or {},
    )
    if model_id is None:
        return sandbox
    for path, content in pi_config_files(model_id).items():
        sandbox.filesystem.write_text(content, path)
    return sandbox


def run(sandbox: modal.Sandbox, command: str, timeout: int = COMMAND_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    process = sandbox.exec("bash", "-c", command, timeout=timeout)
    stdout = process.stdout.read()
    stderr = process.stderr.read()
    return process.wait(), stdout, stderr
