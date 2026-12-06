"""One-time setup: Modal Shared Endpoint, proxy token, and the Modal Secret that holds it.

Shared Endpoints are billed per token. Safe to re-run: existing resources are reused.
Prints the endpoint hostname, which is the model id to give Pi.

    uv run setup_endpoint.py
"""

import json
import subprocess
import sys
import time
from urllib.parse import urlparse

import modal

from pi_sandbox import PROXY_SECRET_NAME

ENDPOINT_NAME = "zerosearch-ds41-flash"
ENDPOINT_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
PROXY_TOKEN_NAME = "pi-sandbox"
# A new proxy token can reach no environment until it is allowed into one.
MODAL_ENVIRONMENT = "main"
PROVISION_POLL_SECONDS = 10
PROVISION_ATTEMPTS = 60


def modal_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "modal", *args], capture_output=True, text=True)


def wait_until_provisioned() -> dict | None:
    for _ in range(PROVISION_ATTEMPTS):
        info = modal_cli("endpoint", "info", ENDPOINT_NAME, "--json")
        if info.returncode != 0:
            print(info.stderr, file=sys.stderr)
            return None
        details = json.loads(info.stdout)
        if details["status"] != "provisioning":
            return details
        time.sleep(PROVISION_POLL_SECONDS)
    return None


def ensure_endpoint() -> str | None:
    """Return the endpoint hostname, creating the endpoint if it does not exist."""
    if modal_cli("endpoint", "info", ENDPOINT_NAME, "--json").returncode != 0:
        created = modal_cli("endpoint", "create", "--shared", "--model", ENDPOINT_MODEL, "--name", ENDPOINT_NAME)
        print(created.stdout, created.stderr, file=sys.stderr)
        if created.returncode != 0:
            return None
    details = wait_until_provisioned()
    if details is None or not details["service_url"]:
        return None
    return urlparse(details["service_url"]).hostname


def allow_token_in_environment(token_id: str) -> None:
    allowed = modal_cli("workspace", "proxy-tokens", "allow", token_id, MODAL_ENVIRONMENT)
    print(allowed.stdout, allowed.stderr, file=sys.stderr)


def ensure_secret() -> None:
    """Create a proxy token and store it straight into a Modal Secret; it is never printed or written to disk."""
    if any(secret.name == PROXY_SECRET_NAME for secret in modal.Secret.objects.list()):
        return
    token = modal.Workspace.from_context().proxy_tokens.create(name=PROXY_TOKEN_NAME)
    modal.Secret.objects.create(
        PROXY_SECRET_NAME,
        {"MODAL_PROXY_TOKEN_ID": token.token_id, "MODAL_PROXY_TOKEN_SECRET": token.token_secret},
    )
    allow_token_in_environment(token.token_id)
    print(f"created proxy token {token.token_id} and secret {PROXY_SECRET_NAME}", file=sys.stderr)


def main() -> int:
    ensure_secret()  # Modal refuses to create a Shared Endpoint before a proxy token exists.
    hostname = ensure_endpoint()
    if not hostname:
        print("could not determine the endpoint hostname", file=sys.stderr)
        return 1
    print(hostname)
    return 0


if __name__ == "__main__":
    sys.exit(main())
