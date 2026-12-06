"""zslab-gateway: the lab copy of the GPU gateway (5 GPUs per pool).

Diff from the original `gateway/app.py` (kept deliberately small):
  - APP_NAME is `zslab-gateway`; the hub it talks to is `zslab-hub`.
  - GPU slots are counted per POOL: the splats launch (city, `lab-6ac991`) has
    its own 5, and every other lab launch (the Kaggle problems) shares 5.
  - Its OWN Dicts: `zslab-gateway-state` and `zslab-gpu-slots`. Never the
    zerosearch-* ones -- sharing `zerosearch-gpu-slots` would steal the live
    run's GPUs.
  - Only agent ids starting with `lab-` are accepted.
  - Before a non-preflight experiment runs, it asks the lab hub
    `POST /gate/experiment {agent_id, exp_id}` and refuses with status
    `loop_gate` when the answer is not `allow`.
  - The experiment image is resolved from the repo's `image/base.py` two
    directories up (this copy lives in `lab/gateway/`).
  - Events go to the lab hub. The experiment runs still live on the shared
    `zerosearch-runs` volume (lab ids are `lab-...`, so they never collide)
    and the shared model cache stays on `zerosearch-weights`.
Hidden-tile rejection is unchanged from the original.

`run_experiment(agent_id, exp_id, gpu, timeout_s, tiles, gpu_count, allow_hidden)`
is a Modal Function (SDK-callable) that enforces, in order:
  killswitch -> dev-tiles-only -> pool <=5-GPU
  semaphore (modal.Dict conditional-put slots with leases) -> then runs
  /runs/<agent_id>/<exp_id>/run.py inside the prebuilt image with cityzero-sf
  read-only at /data, the exp dir at /work, weights rw at /weights (model and
  package caches downloaded by experiments persist there).
It logs experiment_started/finished events to the hub and returns
{status, stdout_tail, outputs, cost_usd, ...}.

An ASGI endpoint in the same app gives token-holding sandboxes access:
  POST /run  -> {call_id}      (spawns run_experiment)
  POST /preflight -> {call_id} (one tile on CPU, scratch outputs;
                                run.py receives ZEROSEARCH_PREFLIGHT=1)
  GET  /run/{call_id} -> 202 while running, 200 with the result
  POST /run/{call_id}/cancel, GET /slots, GET /

Deploy:  cd lab/gateway && modal deploy app.py
Set ZS_PREBUILT_IMAGE=0 at deploy time to force the light fallback image.
"""

import modal

APP_NAME = "zslab-gateway"
HUB_APP_NAME = "zslab-hub"
RUNS_VOLUME_NAME = "zerosearch-runs"
DATA_VOLUME_NAME = "cityzero-sf"
PRIVATE_VOLUME_NAME = "zerosearch-private"
WEIGHTS_VOLUME_NAME = "zerosearch-weights"
STATE_DICT_NAME = "zslab-gateway-state"
SLOTS_DICT_NAME = "zslab-gpu-slots"

RUNS_MOUNT = "/runs"
DATA_MOUNT = "/data"
PRIVATE_MOUNT = "/private"
WEIGHTS_MOUNT = "/weights"

SPLATS_LAUNCH_ID = "lab-6ac991"  # the city launch: its own GPU pool
POOL_CAPS = {"splats": 5, "kaggle": 5}  # Kaggle launches share one pool
MAX_POOL_SLOTS = max(POOL_CAPS.values())
MAX_TOTAL_SLOTS = sum(POOL_CAPS.values())
MAX_TIMEOUT_S = 1800
MAX_GPU_COUNT = MAX_POOL_SLOTS
WORKER_TIMEOUT_S = MAX_TIMEOUT_S + 180
RUN_EXPERIMENT_TIMEOUT_S = MAX_TIMEOUT_S + 900  # room for queue wait + cleanup
DEFAULT_QUEUE_WAIT_S = 180.0
MAX_QUEUE_WAIT_S = 600.0
SLOT_LEASE_GRACE_S = 180
STDOUT_TAIL_BYTES = 8192
HUB_POST_TIMEOUT_S = 10
LOOP_GATE_TIMEOUT_S = 30
PREFLIGHT_TIMEOUT_S = 60

# $/GPU-hour from `modal billing rates` (see WORKING.md 16:20 entry).
GPU_RATES_USD_PER_HOUR = {
    "cpu": 0.10,
    "L4": 0.74,
    "L40S": 1.99,
    "A100-80GB": 2.69,
    "H100": 4.29,
}
ALLOWED_GPUS = tuple(GPU_RATES_USD_PER_HOUR)

import os  # noqa: E402


def _experiment_image() -> tuple[modal.Image, bool]:
    """Prebuilt image/base.py image if importable; else a light CUDA fallback."""
    if os.environ.get("ZS_PREBUILT_IMAGE", "1") == "1":
        try:
            import sys
            from pathlib import Path

            image_dir = str(Path(__file__).resolve().parents[2] / "image")
            if Path(image_dir, "base.py").exists():
                sys.path.insert(0, image_dir)
                import base as zs_base  # noqa: PLC0415

                # base.py's tail now removes /root/.local/share/mamba itself
                # (Modal's uv-into-micromamba injection aborts on the stray
                # dir) and ships /opt/zs (glomap wrapper + README), so use the
                # canonical image as-is.
                return zs_base.base_image, True
        except Exception as exc:
            print(f"prebuilt image unavailable ({exc}); using fallback", flush=True)
    fallback = modal.Image.from_registry(
        "nvidia/cuda:12.8.1-runtime-ubuntu22.04", add_python="3.12"
    ).apt_install("ca-certificates")
    return fallback, False


experiment_image, USING_PREBUILT = _experiment_image()
experiment_image = experiment_image.add_local_python_source("exp_files")
ctrl_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi[standard]")
    .add_local_python_source("exp_files")
)

app = modal.App(APP_NAME)
runs_volume = modal.Volume.from_name(RUNS_VOLUME_NAME, create_if_missing=True, version=2)
data_volume = modal.Volume.from_name(DATA_VOLUME_NAME, create_if_missing=True, version=2)
private_volume = modal.Volume.from_name(PRIVATE_VOLUME_NAME, create_if_missing=True, version=2)
weights_volume = modal.Volume.from_name(WEIGHTS_VOLUME_NAME, create_if_missing=True, version=2)
state = modal.Dict.from_name(STATE_DICT_NAME, create_if_missing=True)
slots = modal.Dict.from_name(SLOTS_DICT_NAME, create_if_missing=True)
token_secret = modal.Secret.from_name("zerosearch-token")

# Record which experiment image was chosen at deploy time (containers can't
# re-derive it: ../image/base.py isn't shipped to them).
if not os.environ.get("MODAL_TASK_ID"):
    try:
        state["gateway_prebuilt_image"] = USING_PREBUILT
    except Exception:
        pass


def _sget(key, default):
    try:
        return state[key] if key in state else default
    except Exception:
        return default


def _parse_gpu(gpu: str) -> tuple[str, int] | None:
    """Accept 'L4' or 'L4:2'; returns (base, count) or None."""
    parts = str(gpu).split(":")
    base = parts[0]
    if base not in ALLOWED_GPUS:
        return None
    count = int(parts[1]) if len(parts) > 1 else 1
    if base == "cpu":
        count = 1
    if count < 1 or count > MAX_GPU_COUNT:
        return None
    return base, count


def _rate(base: str) -> float:
    return GPU_RATES_USD_PER_HOUR[base]


def _hub_url() -> str:
    url = os.environ.get("ZSLAB_HUB_URL") or _sget("hub_url", None)
    if url:
        return url.rstrip("/")
    try:
        return modal.Function.from_name(HUB_APP_NAME, "api").get_web_url().rstrip("/")
    except Exception:
        return ""


def _tee_stdio(log_path: str, commit=None, every_s: float = 30.0) -> None:
    """Mirror container stdout+stderr into a volume file — container logs die
    with the app; this keeps them on the central volume."""
    import sys
    import time
    from pathlib import Path

    try:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        fh = open(log_path, "a", buffering=1)
    except Exception:
        return

    class _Tee:
        def __init__(self, orig):
            self.orig = orig
            self.last = 0.0

        def write(self, s):
            try:
                fh.write(s)
                if commit and time.time() - self.last > every_s:
                    commit()
                    self.last = time.time()
            except Exception:
                pass
            return self.orig.write(s)

        def flush(self):
            try:
                fh.flush()
            except Exception:
                pass
            return self.orig.flush()

    sys.stdout = _Tee(sys.stdout)
    sys.stderr = _Tee(sys.stderr)


def _glog(record: dict) -> None:
    """Append-only durable gateway log on the runs volume — every decision the
    gateway makes (submissions, rejections, GPU decisions, outcomes) lands here
    even when the hub is unreachable."""
    import json
    import time
    from pathlib import Path

    try:
        path = Path(RUNS_MOUNT) / "gateway_log.jsonl"
        with open(path, "a") as fh:
            fh.write(json.dumps({"t": time.time(), **record}, separators=(",", ":")) + "\n")
        # Mutations commit eagerly; request access lines at most every 10s.
        _glog.last_commit = getattr(_glog, "last_commit", 0.0)
        if record.get("kind") != "request" or time.time() - _glog.last_commit > 10:
            runs_volume.commit()
            _glog.last_commit = time.time()
    except Exception:
        pass


def _post_event(ev: dict) -> bool:
    import json
    import urllib.request

    hub = _hub_url()
    if not hub:
        _glog({"kind": "event_post_failed", "error": "lab hub url unknown", "event": ev})
        return False
    try:
        req = urllib.request.Request(
            f"{hub}/events",
            data=json.dumps(ev).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Zerosearch-Token": os.environ.get("ZEROSEARCH_TOKEN", ""),
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=HUB_POST_TIMEOUT_S).read()
        return True
    except Exception as exc:
        print(f"hub event post failed ({ev.get('kind')}): {exc}", flush=True)
        _glog({"kind": "event_post_failed", "error": str(exc)[:200], "event": ev})
        return False


def _loop_gate(agent_id: str, exp_id: str) -> dict:
    """Ask the lab hub whether this experiment may run this cycle.

    Returns the hub's answer `{allow, missing, reason, p}`; `missing` is passed
    through unchanged (the Pi extension tells the agent which steps to finish).
    Fails closed: an unreachable hub means no experiment, because this call is
    the only thing that enforces the research loop on the GPU path.
    """
    import json
    import urllib.error
    import urllib.request

    hub = _hub_url()
    if not hub:
        return {"allow": False, "missing": [], "reason": "lab hub url unknown", "p": None}
    body = json.dumps({"agent_id": agent_id, "exp_id": exp_id}).encode()
    req = urllib.request.Request(
        f"{hub}/gate/experiment",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Zerosearch-Token": os.environ.get("ZEROSEARCH_TOKEN", ""),
        },
        method="POST",
    )
    try:
        raw = urllib.request.urlopen(req, timeout=LOOP_GATE_TIMEOUT_S).read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()  # the hub sends {allow, missing, reason} with its error codes too
    except Exception as exc:
        return {"allow": False, "missing": [],
                "reason": f"loop gate unavailable: {type(exc).__name__}: {exc}"[:300], "p": None}
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError:
        return {"allow": False, "missing": [],
                "reason": f"loop gate returned non-JSON: {raw[:200]!r}", "p": None}
    missing = answer.get("missing")
    p = answer.get("p")
    return {
        "allow": bool(answer.get("allow")),
        "missing": missing if isinstance(missing, list) else [],
        "reason": str(answer.get("reason") or answer.get("detail") or ""),
        "p": p if isinstance(p, (int, float)) else None,
    }


def _launch_id(agent_id: str) -> str:
    """`lab-6ac991-r06` / `lab-6ac991-h01` -> `lab-6ac991`. Agent ids are
    lab-<launch>-<letter><NN>; the launch id is the first two dash parts."""
    return "-".join(str(agent_id).split("-")[:2])


def _pool_of(agent_id: str) -> str:
    return "splats" if _launch_id(agent_id) == SPLATS_LAUNCH_ID else "kaggle"


def _pool_caps() -> dict:
    """The deployed caps, overridable at runtime via zslab-gateway-state so a
    quota squeeze can be handled without a redeploy."""
    stored = _sget("pool_caps", None)
    if isinstance(stored, dict):
        return {pool: int(stored.get(pool, cap)) for pool, cap in POOL_CAPS.items()}
    return dict(POOL_CAPS)


def _acquire_slots(owner: str, n: int, lease_s: float, wait_s: float,
                   pool: str, slot_count: int | None = None) -> list[str] | None:
    """Grab n of the pool's Dict slot keys via atomic put-if-absent. Leases let
    a dead owner's slots be reclaimed. Each pool has its own cap, so a launch in
    one pool can never starve another."""
    import time

    cap = _pool_caps().get(pool, 0)
    if slot_count is None:
        slot_count = cap
    slot_count = min(slot_count, cap)
    got: list[str] = []
    deadline = time.time() + wait_s
    try:
        while len(got) < n and time.time() < deadline:
            progressed = False
            now = time.time()
            for i in range(slot_count):
                if len(got) >= n:
                    break
                key = f"slot:{pool}:{i}"
                cur = slots[key] if key in slots else None
                if cur and cur.get("expires", 0) > now:
                    continue
                if cur:
                    try:
                        slots.pop(key)
                    except Exception:
                        pass
                try:
                    if slots.put(
                        key, {"owner": owner, "pool": pool, "expires": now + lease_s}, skip_if_exists=True
                    ):
                        got.append(key)
                        progressed = True
                except Exception:
                    pass
            if len(got) < n and not progressed:
                time.sleep(2)
    except Exception:
        pass
    if len(got) >= n:
        return got
    for key in got:
        try:
            slots.pop(key)
        except Exception:
            pass
    return None


def _release_slots(keys: list[str]) -> None:
    for key in keys:
        try:
            slots.pop(key)
        except Exception:
            pass


def _decide_gpu(requested: str, count: int) -> tuple[str, int, str]:
    """Grant the requested GPU as-is. Capacity (the GPU semaphore / slot limit)
    is the only constraint; there is no tier or budget gate."""
    return requested, count, f"granted {requested}"


def _hidden_tile_ids() -> set[str]:
    import json
    from pathlib import Path

    path = Path(PRIVATE_MOUNT) / "hidden_tiles.json"
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text())
    except Exception:
        return set()
    if isinstance(data, list):
        return set(map(str, data))
    if isinstance(data, dict):
        for key in ("hidden", "hidden_tiles", "tiles"):
            if isinstance(data.get(key), list):
                return set(map(str, data[key]))
    return set()


def _valid_tile_ids() -> set[str] | None:
    import json
    from pathlib import Path

    path = Path(DATA_MOUNT) / "tiles" / "tiles.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    if isinstance(data, dict):
        if "tiles" in data and isinstance(data["tiles"], list):
            return {str(t.get("tile_id", t.get("id", t))) if isinstance(t, dict) else str(t) for t in data["tiles"]}
        return set(map(str, data.keys()))
    if isinstance(data, list):
        return {str(t.get("tile_id", t.get("id"))) if isinstance(t, dict) else str(t) for t in data}
    return None


def _run_preflight(source_dir, agent_id: str, exp_id: str, tile: str, timeout_s: int) -> dict:
    """Run a candidate's CPU smoke path with a throwaway output directory."""
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    if not (source_dir / "run.py").is_file():
        return {"status": "no_run_py", "error": "Experiment run.py was not found"}
    with tempfile.TemporaryDirectory(prefix="zs-preflight-") as tmp:
        work = Path(tmp) / "experiment"
        shutil.copytree(source_dir, work, ignore=shutil.ignore_patterns(
            "out", "__pycache__", "run.log", "gateway_fn_stdout.log"), symlinks=True)
        out = work / "out"
        out.mkdir()
        env = {
            **os.environ,
            "ZEROSEARCH_PREFLIGHT": "1",
            "CUDA_VISIBLE_DEVICES": "",
            "ZEROSEARCH_TILES": tile,
            "ZEROSEARCH_AGENT_ID": agent_id,
            "ZEROSEARCH_EXP_ID": exp_id,
            "DATA_DIR": DATA_MOUNT,
            "WORK_DIR": str(work),
            "HF_HOME": f"{WEIGHTS_MOUNT}/hf",
        }
        with tempfile.TemporaryFile() as log:
            command = ["python", "run.py"]
            if tile:
                command += ["--tiles", tile]
            command += ["--work-dir", str(work)]
            try:
                proc = subprocess.run(
                    command,
                    cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired:
                proc = None
            log.seek(max(0, log.tell() - STDOUT_TAIL_BYTES))
            tail = log.read().decode("utf-8", errors="replace")
        outputs = sorted(str(p.relative_to(work)) for p in out.rglob("*") if p.is_file())
        result = {"stdout_tail": tail, "outputs": outputs, "preflight": True}
        if proc is None:
            return {**result, "status": "timeout", "error": "CPU preflight timed out"}
        if proc.returncode:
            return {**result, "status": "error", "returncode": proc.returncode}
        if not outputs:
            return {**result, "status": "no_outputs", "error": "CPU preflight wrote no files under out/"}
        return {**result, "status": "ok", "returncode": 0}


@app.function(
    image=experiment_image,
    volumes={
        DATA_MOUNT: data_volume.with_mount_options(read_only=True),
        RUNS_MOUNT: runs_volume.with_mount_options(read_only=True),
        WEIGHTS_MOUNT: weights_volume.with_mount_options(read_only=True),
    },
    cpu=2, memory=4096, timeout=PREFLIGHT_TIMEOUT_S + 30, max_containers=4,
)
def worker_preflight(agent_id: str, exp_id: str, tile: str, timeout_s: int,
                     files: dict | None = None) -> dict:
    import tempfile
    from pathlib import Path

    from exp_files import write_experiment_files

    try:
        runs_volume.reload()
    except Exception as error:
        print(f"preflight volume reload failed: {error}")
    with tempfile.TemporaryDirectory(prefix="zs-staged-") as staged:
        # Files sent with the request win: the volume view can be stale.
        if write_experiment_files(Path(staged), agent_id, exp_id, files):
            return _run_preflight(Path(staged) / agent_id / exp_id, agent_id, exp_id, tile, timeout_s)
    return _run_preflight(Path(RUNS_MOUNT) / agent_id / exp_id, agent_id, exp_id, tile, timeout_s)


def _worker(agent_id: str, exp_id: str, tiles: list[str], timeout_s: int,
            files: dict | None = None) -> dict:
    """Runs inside the GPU/CPU container: executes run.py with a timeout."""
    import os
    import shutil
    import subprocess
    import time
    from pathlib import Path

    from exp_files import write_experiment_files

    entered = time.time()
    try:
        runs_volume.reload()
    except Exception as error:
        print(f"worker volume reload failed: {error}")
    # Files sent with the request win: a warm container's volume view can be stale.
    write_experiment_files(Path(RUNS_MOUNT), agent_id, exp_id, files)
    work_dir = Path(RUNS_MOUNT) / agent_id / exp_id
    run_py = work_dir / "run.py"
    if not run_py.exists():
        return {"status": "no_run_py", "entered": entered, "finished": time.time()}

    out_dir = work_dir / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / "run.log"
    env = {
        **os.environ,
        "ZEROSEARCH_TILES": ",".join(tiles),
        "ZEROSEARCH_AGENT_ID": agent_id,
        "ZEROSEARCH_EXP_ID": exp_id,
        "DATA_DIR": DATA_MOUNT,
        "WORK_DIR": str(work_dir),
        "HF_HOME": f"{WEIGHTS_MOUNT}/hf",
        # /weights is writable in the workers: downloads and pip installs
        # persist across runs so later experiments reuse them.
        "HUGGINGFACE_HUB_CACHE": f"{WEIGHTS_MOUNT}/hf/hub",
        "TORCH_HOME": f"{WEIGHTS_MOUNT}/torch",
        "XDG_CACHE_HOME": f"{WEIGHTS_MOUNT}/cache",
        "PIP_CACHE_DIR": f"{WEIGHTS_MOUNT}/pip",
        # `pip install --user` lands on the volume (user site is on sys.path).
        "PYTHONUSERBASE": f"{WEIGHTS_MOUNT}/python",
    }
    tiles_arg = ",".join(tiles)
    command = ["python", "run.py"]
    if tiles:
        command += ["--tiles", tiles_arg]
    command += ["--work-dir", str(work_dir)]
    status, returncode = "ok", 0
    try:
        with open(log_path, "wb") as log:
            proc = subprocess.run(
                command,
                cwd=work_dir,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout_s,
            )
        returncode = proc.returncode
        if returncode != 0:
            status = "error"
    except subprocess.TimeoutExpired:
        status, returncode = "timeout", None
    finished = time.time()

    gpu_name = ""
    if shutil.which("nvidia-smi"):
        smi = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
        )
        gpu_name = smi.stdout.strip().splitlines()[0] if smi.stdout.strip() else ""

    outputs = []
    if out_dir.exists():
        outputs = sorted(
            str(p.relative_to(work_dir)) for p in out_dir.rglob("*") if p.is_file()
        )
    try:
        runs_volume.commit()
    except Exception:
        pass
    try:
        weights_volume.commit()  # best effort: keep downloaded models/packages
    except Exception as error:
        print(f"weights volume commit failed: {error}")

    tail = ""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - STDOUT_TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
    except Exception:
        pass
    return {
        "status": status,
        "returncode": returncode,
        "stdout_tail": tail,
        "outputs": outputs,
        "gpu_name": gpu_name,
        "entered": entered,
        "finished": finished,
    }


_WORKER_VOLUMES = {
    DATA_MOUNT: data_volume.with_mount_options(read_only=True),
    RUNS_MOUNT: runs_volume,
    # Writable: experiments download models/packages/datasets into it.
    WEIGHTS_MOUNT: weights_volume,
}
_WORKER_KWARGS = dict(
    image=experiment_image,
    volumes=_WORKER_VOLUMES,
    cpu=8,
    memory=32768,
    timeout=WORKER_TIMEOUT_S,
    max_containers=MAX_TOTAL_SLOTS,
)

WORKER_FUNCS = {
    "cpu": app.function(
        name="worker_cpu",
        image=experiment_image,
        volumes=_WORKER_VOLUMES,
        cpu=4,
        memory=16384,
        timeout=WORKER_TIMEOUT_S,
        max_containers=MAX_TOTAL_SLOTS,
    )(_worker)
}
for _gpu in ("L4", "L40S", "A100-80GB", "H100"):
    WORKER_FUNCS[_gpu] = app.function(
        name="worker_" + _gpu.lower().replace("-", "_"), gpu=_gpu, **_WORKER_KWARGS
    )(_worker)


@app.function(
    image=ctrl_image,
    volumes={
        RUNS_MOUNT: runs_volume,  # rw: gateway_log.jsonl + fn stdout live here
        DATA_MOUNT: data_volume.with_mount_options(read_only=True),
        PRIVATE_MOUNT: private_volume.with_mount_options(read_only=True),
    },
    secrets=[token_secret],
    timeout=RUN_EXPERIMENT_TIMEOUT_S,
    max_containers=32,
)
def run_experiment(
    agent_id: str,
    exp_id: str,
    gpu: str = "L4",
    timeout_s: int = MAX_TIMEOUT_S,
    tiles: list[str] = (),
    gpu_count: int = 1,
    allow_hidden: bool = False,
    queue_wait_s: float = DEFAULT_QUEUE_WAIT_S,
    justification: str = "",
    cpu_preflight: bool = False,
    files: dict | None = None,
    problem: str = "",
) -> dict:
    import re
    import time
    from pathlib import Path

    started = time.time()
    result = {
        "status": "error",
        "agent_id": agent_id,
        "exp_id": exp_id,
        "stdout_tail": "",
        "outputs": [],
        "cost_usd": 0.0,
    }
    _glog({"kind": "run_submitted", "agent_id": agent_id, "exp_id": exp_id,
           "gpu": gpu, "gpu_count": gpu_count, "timeout_s": timeout_s,
           "tiles": tiles, "justification": justification[:300]})
    if not cpu_preflight:
        _tee_stdio(f"{RUNS_MOUNT}/{agent_id}/{exp_id}/gateway_fn_stdout.log",
                   runs_volume.commit)

    def _reject(status: str, error: str = "") -> dict:
        _glog({"kind": "run_rejected", "agent_id": agent_id, "exp_id": exp_id,
               "status": status, "error": error})
        return {**result, "status": status, "error": error}

    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (agent_id, exp_id)):
        return _reject("invalid_id", "invalid agent or experiment id")
    if not agent_id.startswith("lab-"):
        return _reject("invalid_agent", "the lab gateway only accepts agent ids starting with lab-")
    launch_id = _launch_id(agent_id)
    launch = _sget(f"launch:{launch_id}", {})
    if launch and not exp_id.startswith(f"{agent_id}-"):
        return _reject("invalid_id", f"experiment id must begin with {agent_id}-")
    if launch and time.time() >= launch["deadline"]:
        return _reject("deadline", "launch deadline reached")
    if cpu_preflight:
        if len(tiles) > 1 or (len(tiles) != 1 and not problem):
            return _reject("invalid_tiles", "CPU preflight requires exactly one dev tile")
        if _sget("killswitch", False):
            return _reject("killswitch")
        tile = str(tiles[0]) if tiles else ""
        valid = _valid_tile_ids()
        if tile and (tile in _hidden_tile_ids() or valid is None or tile not in valid):
            return _reject("invalid_tiles", "CPU preflight requires a known dev tile")
        limit = max(1, min(int(timeout_s), PREFLIGHT_TIMEOUT_S))
        try:
            return {**result, **worker_preflight.remote(agent_id, exp_id, tile, limit, files)}
        except Exception as exc:
            return _reject("preflight_failed", str(exc)[-STDOUT_TAIL_BYTES:])
    preflight = launch.get("preflight", False)

    parsed = _parse_gpu(gpu)
    if not parsed:
        return _reject("invalid_gpu", f"gpu must be one of {ALLOWED_GPUS} optionally with :<1-{MAX_GPU_COUNT}>")
    base, count = parsed
    if gpu_count and gpu_count > 1 and base != "cpu":
        count = gpu_count
        if count > MAX_GPU_COUNT:
            return _reject("invalid_gpu")
    if preflight and base != "cpu":
        base, count = "L4", 1
    timeout_s = max(1, min(int(timeout_s), MAX_TIMEOUT_S))
    queue_wait_s = max(0.0, min(float(queue_wait_s), MAX_QUEUE_WAIT_S))
    tiles = [str(t) for t in tiles]

    if _sget("killswitch", False):
        _glog({"kind": "run_rejected", "agent_id": agent_id, "exp_id": exp_id,
               "status": "killswitch"})
        _post_event(
            {
                "agent_id": agent_id,
                "kind": "experiment_finished",
                "gpu_type": base,
                "gpu_count": count,
                "cost_usd": 0.0,
                "payload": {"exp_id": exp_id, "status": "killswitch"},
            }
        )
        return {**result, "status": "killswitch"}

    hidden = _hidden_tile_ids()
    if hidden and not allow_hidden and not problem:
        bad = [t for t in tiles if t in hidden]
        if bad:
            return _reject("rejected_hidden_tiles",
                           f"tiles not for agents: {bad[:3]}{'...' if len(bad) > 3 else ''}")

    valid = _valid_tile_ids()
    if valid is not None and not problem:
        bad = [t for t in tiles if t not in valid]
        if bad:
            return _reject("unknown_tiles",
                           f"unknown tile ids: {bad[:3]}{'...' if len(bad) > 3 else ''}")

    try:
        runs_volume.reload()
    except Exception as error:
        print(f"dispatcher volume reload failed: {error}")
    sent_run_py = isinstance(files, dict) and "run.py" in files
    if not sent_run_py and not (Path(RUNS_MOUNT) / agent_id / exp_id / "run.py").exists():
        return _reject("no_run_py", f"/runs/{agent_id}/{exp_id}/run.py not found")

    gate = _loop_gate(agent_id, exp_id)
    _glog({"kind": "loop_gate", "agent_id": agent_id, "exp_id": exp_id,
           "allow": gate["allow"], "p": gate["p"], "reason": gate["reason"][:300],
           "missing": [m.get("step") for m in gate["missing"] if isinstance(m, dict)][:20]})
    if not gate["allow"]:
        refused = _reject("loop_gate",
                          gate["reason"] or "experiment not allowed by the research loop")
        refused["missing"] = gate["missing"]
        return refused

    requested_gpu = f"{base}:{count}" if count > 1 else base
    if base != "cpu":
        base, count, reason = _decide_gpu(base, count)
        _post_event(
            {
                "agent_id": agent_id,
                "kind": "gpu_decision",
                "gpu_type": base,
                "gpu_count": count,
                "cost_usd": 0.0,
                "payload": {
                    "exp_id": exp_id,
                    "requested": requested_gpu,
                    "granted": f"{base}:{count}" if count > 1 else base,
                    "reason": reason,
                    "justification": justification[:300],
                },
            }
        )
    result["granted_gpu"] = f"{base}:{count}" if count > 1 else base

    held: list[str] = []
    if base != "cpu":
        lease = timeout_s + SLOT_LEASE_GRACE_S
        held = _acquire_slots(f"{agent_id}/{exp_id}", count, lease, queue_wait_s,
                              _pool_of(agent_id), slot_count=1 if preflight else MAX_POOL_SLOTS)
        if held is None:
            return _reject("gpu_unavailable",
                           f"could not acquire {count} GPU slot(s) in {queue_wait_s:.0f}s")

    call_id = None
    events_ok = True
    try:
        if _sget("killswitch", False) or (launch and time.time() >= launch["deadline"]):
            return _reject("stopped", "killswitch or launch deadline reached")
        if launch:
            timeout_s = min(timeout_s, max(1, int(launch["deadline"] - time.time())))
        events_ok = _post_event(
            {
                "agent_id": agent_id,
                "kind": "experiment_started",
                "gpu_type": base,
                "gpu_count": count,
                "cost_usd": 0.0,
                "payload": {"exp_id": exp_id, "tiles": tiles, "timeout_s": timeout_s},
            }
        )
        fn = WORKER_FUNCS[base]
        if count > 1:
            fn = fn.with_options(gpu=f"{base}:{count}")
        call = fn.spawn(agent_id, exp_id, tiles, timeout_s, files)
        call_id = call.object_id
        try:
            out = call.get(timeout=timeout_s + 120)
        except TimeoutError:
            try:
                call.cancel(terminate_containers=True)
            except Exception:
                pass
            out = {"status": "timeout", "entered": started, "finished": time.time()}
        except Exception as exc:
            out = {
                "status": "crashed",
                "error": f"{type(exc).__name__}: {exc}"[:500],
                "entered": started,
                "finished": time.time(),
            }
    finally:
        _release_slots(held)

    seconds = max(0.0, float(out.get("finished", time.time())) - float(out.get("entered", started)))
    cost = round(_rate(base) * count * seconds / 3600.0, 6)
    events_ok = (
        _post_event(
            {
                "agent_id": agent_id,
                "kind": "experiment_finished",
                "gpu_type": base,
                "gpu_count": count,
                "cost_usd": cost,
                "payload": {
                    "exp_id": exp_id,
                    "status": out.get("status"),
                    "seconds": round(seconds, 2),
                    "call_id": call_id,
                    "tiles": tiles,
                },
            }
        )
        and events_ok
    )
    result.update(
        {
            "status": out.get("status", "error"),
            "stdout_tail": out.get("stdout_tail", ""),
            "outputs": out.get("outputs", []),
            "cost_usd": cost,
            "seconds": round(seconds, 2),
            "call_id": call_id,
            "gpu_name": out.get("gpu_name", ""),
            "events_logged": events_ok,
        }
    )
    if out.get("error"):
        result["error"] = out["error"]
    _glog({"kind": "run_finished", "agent_id": agent_id, "exp_id": exp_id,
           "status": result["status"], "error": result.get("error"),
           "cost_usd": cost, "seconds": result["seconds"],
           "call_id": call_id, "granted_gpu": result.get("granted_gpu"),
           "events_logged": events_ok})
    return result


@app.function(
    image=ctrl_image,
    volumes={RUNS_MOUNT: runs_volume},
    secrets=[token_secret],
    scaledown_window=120,
    max_containers=2,
)
@modal.concurrent(max_inputs=32)
@modal.asgi_app()
def api():
    import json
    import os
    import time

    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    TOKEN = os.environ.get("ZEROSEARCH_TOKEN", "")
    api = FastAPI(title=APP_NAME)
    runner = modal.Function.from_name(APP_NAME, "run_experiment")
    _tee_stdio(f"{RUNS_MOUNT}/gateway_api_stdout.log", runs_volume.commit)

    @api.middleware("http")
    async def auth(request: Request, call_next):
        if request.url.path == "/":
            return await call_next(request)
        if not TOKEN or request.headers.get("x-zerosearch-token") != TOKEN:
            return JSONResponse({"error": "missing or bad X-Zerosearch-Token"}, status_code=401)
        return await call_next(request)

    @api.middleware("http")
    async def access_log(request: Request, call_next):
        started = time.time()
        try:
            response = await call_next(request)
        except Exception as exc:
            _glog({"kind": "request", "method": request.method,
                   "path": request.url.path, "status": 500,
                   "ms": int((time.time() - started) * 1000),
                   "error": str(exc)[:300]})
            raise
        _glog({"kind": "request", "method": request.method,
               "path": request.url.path, "status": response.status_code,
               "ms": int((time.time() - started) * 1000)})
        return response

    @api.get("/")
    def root():
        return {
            "ok": True,
            "service": APP_NAME,
            "allowed_gpus": ALLOWED_GPUS,
            "max_gpu_slots": MAX_POOL_SLOTS,
            "gpu_pools": _pool_caps(),
            "prebuilt_image": _sget("gateway_prebuilt_image", USING_PREBUILT),
        }

    def _stage_files(body: dict) -> list[str]:
        """Write the experiment's small files from the request into /runs.

        A running sandbox may not see its own just-written files on the volume
        mount, which made the worker fail with no_run_py. The request carries
        them instead (zs caps the set; this is the server-side guard).
        """
        from pathlib import Path

        from exp_files import write_experiment_files

        written = write_experiment_files(Path(RUNS_MOUNT), str(body["agent_id"]),
                                         str(body["exp_id"]), body.get("files"))
        if written:
            runs_volume.commit()
        return written

    @api.post("/run")
    async def submit(request: Request):
        body = await request.json()
        if not isinstance(body, dict) or not body.get("agent_id") or not body.get("exp_id"):
            raise HTTPException(400, "need agent_id and exp_id")
        _stage_files(body)
        args = {
            "agent_id": body["agent_id"],
            "exp_id": body["exp_id"],
            "gpu": body.get("gpu", "L4"),
            "timeout_s": body.get("timeout_s", MAX_TIMEOUT_S),
            "tiles": body.get("tiles", []),
            "gpu_count": body.get("gpu_count", 1),
            "queue_wait_s": body.get("queue_wait_s", DEFAULT_QUEUE_WAIT_S),
            "justification": body.get("justification", ""),
            "files": body.get("files") if isinstance(body.get("files"), dict) else None,
            "problem": str(body.get("problem") or ""),
        }
        call = await runner.spawn.aio(**args)
        return {"call_id": call.object_id}

    @api.post("/preflight")
    async def submit_preflight(request: Request):
        body = await request.json()
        if not isinstance(body, dict) or not body.get("agent_id") or not body.get("exp_id"):
            raise HTTPException(400, "need agent_id and exp_id")
        tiles = body.get("tiles")
        problem = str(body.get("problem") or "")
        if not isinstance(tiles, list) or len(tiles) > 1 or (len(tiles) != 1 and not problem):
            raise HTTPException(400, "CPU preflight requires exactly one dev tile")
        _stage_files(body)
        call = await runner.spawn.aio(
            agent_id=body["agent_id"], exp_id=body["exp_id"], tiles=tiles,
            timeout_s=body.get("timeout_s", PREFLIGHT_TIMEOUT_S), cpu_preflight=True,
            files=body.get("files") if isinstance(body.get("files"), dict) else None,
            problem=problem,
        )
        return {"call_id": call.object_id}

    @api.get("/run/{call_id}")
    async def result(call_id: str):
        call = modal.FunctionCall.from_id(call_id)
        try:
            return await call.get.aio(timeout=0)
        except TimeoutError:
            return JSONResponse({"status": "running"}, status_code=202)

    @api.post("/run/{call_id}/cancel")
    async def cancel(call_id: str):
        call = modal.FunctionCall.from_id(call_id)
        try:
            await call.cancel.aio(terminate_containers=True)
        except Exception as exc:
            raise HTTPException(500, f"cancel failed: {exc}")
        return {"ok": True}

    @api.get("/slots")
    def slot_status():
        now = time.time()
        caps = _pool_caps()
        used = []
        pools = {}
        for pool, cap in caps.items():
            live = []
            for i in range(cap):
                key = f"slot:{pool}:{i}"
                cur = slots[key] if key in slots else None
                if cur and cur.get("expires", 0) > now:
                    live.append({"slot": key, **cur})
            used.extend(live)
            pools[pool] = {"max": cap, "used": len(live), "free": cap - len(live)}
        total = sum(caps.values())
        return {"max": total, "pools": pools, "used": used, "free": total - len(used)}

    return api
