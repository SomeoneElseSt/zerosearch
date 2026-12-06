"""Names shared by the GPU app, the local driver and the Sandbox-side client."""

import os

# ZS_CPU_ONLY=1 deploys the same app without GPUs (wiring tests at no GPU cost). "cpu" as a GPU
# name only means "no GPU" under such a deploy; on a normal deploy it runs on the default L4.
CPU_ONLY = os.environ.get("ZS_CPU_ONLY") == "1"

APP_NAME = "zerosearch-gpu-probe"
PROBE_FUNCTION = "probe"
GATEWAY_FUNCTION = "gateway"
EVENTS_DICT_NAME = "zerosearch-events"
VOLUME_NAME = "cityzero-sf"
VOLUME_MOUNT = "/vol"

PROBE_GPUS = ["L4", "L40S", "A100-80GB", "H100"]
CHEAPEST_PROBE_GPU = "L4"
GATEWAY_SECRET_NAME = "zerosearch-gpu-gateway"
GATEWAY_PROXY_TOKEN_NAME = "zerosearch-gpu-gateway"
