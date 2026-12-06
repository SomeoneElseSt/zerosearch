"""Pi provider settings for a lab agent sandbox.

Copied from `sandbox/pi_sandbox.py` (`pi_config_files` + its constants) so the
runner image does not have to import the live sandbox package at runtime. The
model endpoint stays the Modal Shared Endpoint; `subq_provider.json` (also
copied) adds the SubQ overflow provider used by driver.py on rate limits.
"""

import json
from pathlib import Path

AGENT_DIR = "/root/.pi/agent"
INFERENCE_BASE_URL = "https://inference.us-west.modal.direct/v1"
PROVIDER_ID = "modal"
PERPLEXITY_MCP_PACKAGE = "@perplexity-ai/mcp-server"
PERPLEXITY_MCP = {"mcpServers": {"perplexity": {
    "command": "npx", "args": ["--no-install", PERPLEXITY_MCP_PACKAGE],
    "env": {"PERPLEXITY_API_KEY": "${PERPLEXITY_API_KEY}"}}}}

LOCAL_DIR = Path(__file__).resolve().parent


def pi_config_files(model_id: str) -> dict[str, str]:
    providers = {
        PROVIDER_ID: {
            "baseUrl": INFERENCE_BASE_URL,
            "api": "openai-completions",
            "apiKey": "${MODAL_PROXY_TOKEN_ID}.${MODAL_PROXY_TOKEN_SECRET}",
            "compat": {"supportsDeveloperRole": False, "supportsStore": False},
            "models": [{
                "id": model_id,
                "name": "SubQ Savant (Modal Shared)",
                "reasoning": True,
                "input": ["text", "image"],
                "contextWindow": 1048576,
                "maxTokens": 32768,
                "cost": {"input": 0.25, "output": 1.0,
                         "cacheRead": 0.005, "cacheWrite": 0},
            }],
        }
    }
    subq_file = LOCAL_DIR / "subq_provider.json"
    if subq_file.exists():
        providers.update(json.loads(subq_file.read_text()))
    settings = {
        "defaultProvider": "subq" if model_id.startswith("subq-") else PROVIDER_ID,
        "defaultModel": model_id,
        "defaultProjectTrust": "never",
        "enableAnalytics": False,
        "enableInstallTelemetry": False,
        "retry": {
            "enabled": True, "maxRetries": 8, "baseDelayMs": 3000,
            "maxAgentDelayMs": 120000,
            "provider": {"maxRetries": 6, "maxRetryDelayMs": 120000,
                         "timeoutMs": 120000},
        },
    }
    return {
        f"{AGENT_DIR}/models.json": json.dumps({"providers": providers}, indent=2),
        f"{AGENT_DIR}/settings.json": json.dumps(settings, indent=2),
        f"{AGENT_DIR}/mcp.json": json.dumps(PERPLEXITY_MCP, indent=2),
    }
