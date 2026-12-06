# GPU probe (`zerosearch-gpu-probe`)

Research agents run in CPU Sandboxes and request GPU experiments through an HTTP gateway.

## Run

Measurements, open items and cautions are in `HANDOFF.md`.

    uv run modal deploy app.py
    uv run python run.py cold                    # L4, L40S, A100-80GB, H100
    uv run python run.py fanout 8
    uv run python run.py io L4 32 us-east        # gpu, first shard (change it to avoid caches), region
    uv run python run.py sandbox L4              # creates the gateway proxy token + Secret if missing
    uv run python run.py gpu-sandbox L4
    uv run python run.py events
    uv run modal run io_diag.py                  # why small reads are slow; makes a scratch Volume
    uv run modal app stop zerosearch-gpu-probe

Afterwards delete the scratch Volume `zerosearch-gpu-probe-scratch` if `io_diag.py` was run.

## VM to GPU: gateway (recommended)

The Sandbox gets only the Modal Secret `zerosearch-gpu-gateway` (a proxy token):

```python
sandbox = modal.Sandbox.create(app=app, image=image, secrets=[modal.Secret.from_name("zerosearch-gpu-gateway")])
url = modal.Function.from_name("zerosearch-gpu-probe", "gateway").get_web_url()
```

Inside, with headers `Modal-Key: $GATEWAY_KEY` and `Modal-Secret: $GATEWAY_SECRET`:

    POST {url}/experiments?gpu=L4      -> {"call_id": "fc-..."}
    GET  {url}/experiments/{call_id}   -> 202 while running, 200 with the result

See `vm.py` (`via_gateway`). A proxy token works on every proxy-auth endpoint in the environments it is allowed into.

## VM to GPU: direct SDK call

Needs a service-user token with the `contributor` role, which can also deploy, delete and read data
in that environment. Use `modal.Client.from_credentials(...)`: `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET`
are ignored inside Modal containers. See `vm.py` (`via_sdk`).

## Timeline

Every run writes `start` and `end` records to the Dict `zerosearch-events`. A `start` with no `end`
means the container was killed, timed out or preempted.
