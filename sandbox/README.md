# Pi in a Modal Sandbox

Runs the Pi coding agent (`@earendil-works/pi-coding-agent` 1.8.0) unattended in a CPU Sandbox,
with a DeepSeek V4.1 Flash 1017 Shared Endpoint as the model.

## Launch

```bash
cd sandbox
uv run setup_endpoint.py      # once; prints the endpoint hostname (= model id)
uv run launch.py --model-id <hostname> \
    --prompt "..." \
    --volume <data-volume>:/data \
    --volume <results-volume>:/results:rw \
    --skills <dir of skill-name/SKILL.md> \
    --max-seconds 1500
```

Exit code: `0` done, `1` Pi or model error, `2` deadline. Event log lands in `out/events.jsonl`.

`uv run verify.py [--model-id <hostname>]` re-checks everything (creates and deletes its own test Volume).

## Image

`pi_sandbox.build_image()`:

- `node:24-bookworm-slim` + Python 3.12
- apt: `bash ca-certificates curl git procps ripgrep`
- `npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.8.0`
- `PI_OFFLINE=1`, workdir `/workspace`
- `agent/` copied to `/root/.pi/agent` (the `background-jobs` and `footer-host` extensions)
- `worker/` copied to `/opt/pi/worker` (`SETUP.md`, `CONTRACT.md`, `worker_tools.py`, `test_worker_tools.py`)
- CPU research deps baked in (`WORKER_PIP_PACKAGES`: numpy, scipy, pillow, matplotlib), so no worker installs anything
- `rpc_agent.py` copied to `/opt/pi/rpc_agent.py`

`models.json` and `settings.json` are written at launch (`pi_config_files`). The API key is
`${MODAL_PROXY_TOKEN_ID}.${MODAL_PROXY_TOKEN_SECRET}`, resolved from the Secret `pi-modal-proxy-token`.

Inside the sandbox the agent command is:

```bash
python3 /opt/pi/rpc_agent.py --prompt "..." --max-seconds 1500
```

## Things to know

- **Do not use `pi -p` for agents that run background jobs.** It exits when the prompt settles, so the
  job's wake-up never arrives. `rpc_agent.py` drives `pi --mode rpc` and exits only once the agent has
  settled and its background jobs are finished.
- **The agent can read the proxy token** (it is in its environment). Set a Modal spend limit before
  running agents unattended. Plan credits are documented as not covering Shared Endpoints.
- **Network is open.** `Sandbox.create` has `outbound_domain_allowlist` / `block_network`; not tried.
- **`launch.py` must stay connected** for the whole run. Fully detached launch is not built or tested.
- **Only the event log and Volumes survive.** Anything else in the sandbox is lost at termination.
  A deadline or crash also kills still-running background jobs.
- A new proxy token can reach no environment until `modal workspace proxy-tokens allow <id> main`.
- Piping a slow RPC command into `pi --mode rpc` and closing stdin at once drops the reply.
- The image has no GPU research tooling (torch, colmap, gsplat): experiments run in the GPU image through `zs experiment run`. CPU deps for analysis live in `/opt/pi/worker` (see `SETUP.md`).
