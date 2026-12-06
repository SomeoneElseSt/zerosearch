"""Shared constants for zerosearch-verifier. Contract: ARCH.md."""

# Volumes
DATA_VOLUME = "cityzero-sf"          # read-only; /data inside containers
RUNS_VOLUME = "zerosearch-runs"      # public: agent code + outputs + dev tile list
PRIVATE_VOLUME = "zerosearch-private"  # verifier only: hidden tiles, renders, ratings
WEIGHTS_VOLUME = "zerosearch-weights"  # HF snapshots (VGGT, MASt3R, DUSt3R)

DATA_MOUNT = "/data"
WORK_MOUNT = "/work"
WEIGHTS_MOUNT = "/weights"
PRIVATE_MOUNT = "/private"

TILES_DIR = "tiles"                  # under DATA_MOUNT
DEV_TILES_PATH = "dev_tiles.json"    # under RUNS_VOLUME root (public)
HIDDEN_TILES_PATH = "hidden_tiles.json"  # under PRIVATE_VOLUME root
STATE_PATH = "state.json"            # champion + Elo, under PRIVATE_VOLUME
RENDERS_DIR = "renders"              # under PRIVATE_VOLUME: renders/<exp>/<tile>/f*.png
VERIFY_DIR = "verify"                # under PRIVATE_VOLUME: verify/<agent>/<exp>/run.py output

# Tile selection
N_DEV_TILES = 6
N_HIDDEN_TILES = 6
DEV_TILE_SEED = 20261205
HIDDEN_TILE_SEED = 424242

# Code floors (fail fast, sanity only — not scores)
MIN_SPLAT_GAUSSIANS = 5_000
MIN_REGISTERED_ABS = 24            # absolute count floor
MIN_REGISTERED_FRACTION = 0.03     # of tile image count
MIN_CAMERA_SPREAD_M = 25.0         # p90-p10 extent of registered camera centers
MIN_FRAME_STD = 0.02               # rendered frame must not be blank/flat
MIN_FRAME_MEAN = 0.02
MAX_FRAME_MEAN = 0.98

# Rendering
RENDER_W = 960
RENDER_H = 540
FLYTHROUGH_FRAMES = 40
JUDGE_FRAMES = 8                    # frames sampled for checklist judging
AB_PAIRS = 6                        # matched viewpoints for A-vs-B

# Judges — Modal Shared Endpoints (vision-capable), reached via inference gateway.
# Three model families for judge diversity (woolly-gong decision): 1 vote each, majority.
INFERENCE_BASE = "https://inference.us-west.modal.direct/v1"
JUDGE_ENDPOINTS = {
    "glm": "stiven-martinez--ep-zerosearch-judge-glm-server.us-west.modal.direct",
    "qwenvl": "stiven-martinez--ep-zerosearch-judge-qwenvl-server.us-west.modal.direct",
    "kimi": "stiven-martinez--ep-zerosearch-judge-kimi-server.us-west.modal.direct",
}
JUDGE_PANEL = ("glm", "qwenvl", "kimi")
JUDGE_MAX_TOKENS = 8

# Hub
HUB_APP = "zerosearch-hub"
HUB_URL = "https://stiven-martinez--zerosearch-hub-api.us-east.modal.run"
HUB_TOKEN_SECRET = "zerosearch-token"      # Modal Secret; env var ZEROSEARCH_TOKEN
GATEWAY_APP = "zerosearch-gateway"
GATEWAY_FUNCTION = "run_experiment"

# Elo
ELO_START = 1200.0
ELO_K = 32.0

# pass bar: registered_fraction must beat both an absolute floor and the
# current champion's fraction on the same tile by this margin
MIN_FRACTION_PASS = 0.30
FRACTION_VS_CHAMPION = 1.25
FAITHFUL_PAIRS = 3  # [real|render] pairs judged per hidden tile

# GPU for verifier-internal rendering/floor checks (not an agent experiment)
VERIFIER_GPU = "L4"
