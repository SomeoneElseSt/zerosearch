"""zerosearch-verifier — renders + judges candidates; defines dev/hidden tiles.

Architecture (ARCH.md): verify(agent_id, exp_id) re-runs the agent's frozen
experiment on hidden tiles in an isolated Sandbox, applies code floors, renders a verifier-chosen
flythrough with gsplat, runs binary LLM-vision judges (checklist + randomized
A-vs-B vs champion, 3 votes majority), emits a `verdict` event to the hub, and
keeps an Elo-style rating. Agents only ever see pass/fail.

Volumes:
- cityzero-sf        (ro)  /data     tiles + images + GPS metadata
- zerosearch-runs    (rw)  /runs     agent code+outputs; dev_tiles.json (public)
- zerosearch-private (rw)  /private  hidden tiles, renders, Elo state (verifier only)
- zerosearch-weights (ro)  /weights  HF snapshots for run.py executions

Local dev/test:
    uv run modal run app.py::main --test-llm        # ping the judge endpoint
    uv run modal run app.py --pick-tiles            # write dev/hidden tile lists
    uv run modal run app.py --baseline tile-0000    # run baseline candidate end-to-end
"""

import json
import os
import re
import shutil
import tarfile
import tempfile
import sys
import time
from pathlib import Path

import modal
from modal.exception import FunctionTimeoutError, SandboxFilesystemNotFoundError
from modal.exception import TimeoutError as ModalTimeoutError

IMAGE_DIR = Path(__file__).resolve().parents[1] / "image"
sys.path.insert(0, str(IMAGE_DIR))
from base import base_image  # shared prebuilt image (torch, gsplat, vggt, colmap)

import config

app = modal.App("zerosearch-verifier")

data_vol = modal.Volume.from_name(config.DATA_VOLUME, version=2)
runs_vol = modal.Volume.from_name(config.RUNS_VOLUME, create_if_missing=True, version=2)
private_vol = modal.Volume.from_name(config.PRIVATE_VOLUME, create_if_missing=True, version=2)
weights_vol = modal.Volume.from_name(config.WEIGHTS_VOLUME, create_if_missing=True, version=2)

cpu_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("numpy", "pillow", "plyfile", "requests")
    .add_local_python_source("config", "judge", "base")
    .add_local_file("baseline/run.py", "/opt/stage/run.py")
    .add_local_dir(str(IMAGE_DIR / "zs"), "/root/zs")
    .add_local_file(str(IMAGE_DIR / "install_gsplat_fastpath.py"), "/root/install_gsplat_fastpath.py")
)
gpu_image = base_image.add_local_python_source("config", "floors", "render")

proxy_secret = modal.Secret.from_name("pi-modal-proxy-token")
try:
    hub_secret = modal.Secret.from_name("zerosearch-token")
    _has_hub_secret = any(s.name == "zerosearch-token" for s in modal.Secret.objects.list())
except Exception:
    hub_secret, _has_hub_secret = None, False

RUNS_MOUNT = "/runs"
MAX_PARALLEL_TILES = 3
STAGE_HEARTBEAT_S = 60


# ---------------------------------------------------------------- tiles ----


@app.function(image=cpu_image, volumes={RUNS_MOUNT: runs_vol, config.PRIVATE_MOUNT: private_vol})
def pick_tiles(n_dev: int = config.N_DEV_TILES, n_hidden: int = config.N_HIDDEN_TILES,
               prefer_area: str = "sunset") -> dict:
    """Choose dev + hidden tiles from tiles.json and write the lists.

    Dev list is public (zerosearch-runs:/dev_tiles.json); hidden list and the
    mapping of which is which live only on zerosearch-private.
    """
    import random

    data = b"".join(data_vol.read_file("tiles/tiles.json"))
    manifest = json.loads(data)
    tiles = [t for t in manifest["tiles"] if t.get("packed", True)]
    if len(tiles) < n_dev + n_hidden:
        return {"ok": False, "error": f"only {len(tiles)} tiles packed"}

    rng_dev = random.Random(config.DEV_TILE_SEED)
    rng_hid = random.Random(config.HIDDEN_TILE_SEED)

    # Prefer dense western SF (Sunset/Richmond): centroid lon < -122.46.
    west = [t for t in tiles if t["centroid"][1] < -122.46]
    pool = west if len(west) >= 2 * (n_dev + n_hidden) else tiles

    by_density = sorted(pool, key=lambda t: -t["count"])
    eligible = by_density[: max(len(by_density) // 2, n_dev + n_hidden)]

    dev = rng_dev.sample(eligible, n_dev)
    hidden_pool = [t for t in eligible if t["id"] not in {d["id"] for d in dev}]
    hidden = rng_hid.sample(hidden_pool, n_hidden)

    runs_path = Path(RUNS_MOUNT) / config.DEV_TILES_PATH
    runs_path.write_text(json.dumps({"dev_tiles": [t["id"] for t in dev], "tiles": dev}, indent=2))
    runs_vol.commit()

    priv = Path(config.PRIVATE_MOUNT)
    (priv / config.HIDDEN_TILES_PATH).write_text(json.dumps({"hidden_tiles": [t["id"] for t in hidden], "tiles": hidden}, indent=2))
    private_vol.commit()
    return {
        "ok": True,
        "dev": [t["id"] for t in dev],
        "hidden": [t["id"] for t in hidden],
        "pool": len(eligible),
        "n_tiles": len(tiles),
    }


def _parse_hidden_ids(data) -> list[str]:
    """Tolerate the formats seasoned-sumac may write: {"hidden":[id|{id}|{tile}],
    "hidden_tiles":[...], "tiles":[...]} or a bare list."""
    if isinstance(data, list):
        items = data
    else:
        items = (data.get("hidden") or data.get("hidden_tiles")
                 or data.get("tiles") or [])
    out = []
    for it in items:
        if isinstance(it, dict):
            out.append(it.get("id") or it.get("tile") or "")
        else:
            out.append(str(it))
    return [t for t in out if t]


@app.function(image=cpu_image, volumes={config.PRIVATE_MOUNT: private_vol})
def hidden_tile_ids() -> list[str]:
    p = Path(config.PRIVATE_MOUNT) / config.HIDDEN_TILES_PATH
    if not p.exists():
        return []
    return _parse_hidden_ids(json.loads(p.read_text()))


def _hidden_tile_ids_mounted() -> list[str]:
    """Read hidden tiles from the mounted private volume (inside verify)."""
    private_vol.reload()  # warm containers must see manifest updates
    p = Path(config.PRIVATE_MOUNT) / config.HIDDEN_TILES_PATH
    if not p.exists():
        return []
    return _parse_hidden_ids(json.loads(p.read_text()))


# ------------------------------------------------------------- run.py ----


@app.function(
    image=gpu_image,
    gpu="A100-80GB",
    volumes={
        config.DATA_MOUNT: data_vol,
        RUNS_MOUNT: runs_vol,
        config.WEIGHTS_MOUNT: weights_vol,
    },
    timeout=1800,
    max_containers=2,
)
def exec_run_py(agent_id: str, exp_id: str, tiles: list[str], timeout_s: int = 1700) -> dict:
    """DEV path mirroring the gateway worker: runs <a>/<e>/run.py in the image.

    Same contract as gateway/_worker: cwd=work dir, `--tiles <csv>`,
    `--work-dir <dir>`, env ZEROSEARCH_TILES/DATA_DIR/WORK_DIR/HF_HOME.
    zerosearch-private is never mounted here (agent code must not see it).
    """
    import subprocess

    work = Path(RUNS_MOUNT) / agent_id / exp_id
    (work / "out").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "ZEROSEARCH_TILES": ",".join(tiles),
            "ZEROSEARCH_AGENT_ID": agent_id,
            "ZEROSEARCH_EXP_ID": exp_id,
            "DATA_DIR": config.DATA_MOUNT,
            "WORK_DIR": str(work),
            "HF_HOME": f"{config.WEIGHTS_MOUNT}/hf",
        }
    )
    proc = subprocess.run(
        ["python", "run.py", "--tiles", ",".join(tiles), "--work-dir", str(work)],
        cwd=work,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        env=env,
    )
    runs_vol.reload()
    return {
        "status": "ok" if proc.returncode == 0 else "error",
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-8000:],
        "stderr_tail": proc.stderr[-8000:],
    }


def _freeze_experiment(agent_id: str, exp_id: str) -> Path | None:
    source = Path(RUNS_MOUNT) / agent_id / exp_id
    frozen = Path(config.PRIVATE_MOUNT) / "frozen" / exp_id
    if frozen.is_dir():
        return frozen
    if not (source / "run.py").is_file() or source.is_symlink():
        return None
    frozen.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=frozen.parent) as staging:
        snapshot = Path(staging) / "candidate"
        shutil.copytree(source, snapshot, symlinks=True)
        snapshot.rename(frozen)
    private_vol.commit()
    return frozen


@app.function(
    image=cpu_image,
    volumes={RUNS_MOUNT: runs_vol.with_mount_options(read_only=True),
             config.PRIVATE_MOUNT: private_vol},
    timeout=2100,
    max_containers=4,
)
def verify_exec(agent_id: str, vexp: str, tiles: list[str], timeout_s: int = 1700,
                replay_gpu: str = "A100-80GB") -> dict:
    """Replay one frozen experiment in a network-isolated GPU sandbox."""
    exp_id = vexp.rsplit("--v", 1)[0]
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in (agent_id, exp_id, vexp)):
        return {"status": "invalid_id"}
    private_vol.reload()
    runs_vol.reload()
    frozen = _freeze_experiment(agent_id, exp_id)
    if frozen is None:
        return {"status": "no_run_py"}
    entered = time.time()
    work = Path(config.PRIVATE_MOUNT) / config.VERIFY_DIR / agent_id / vexp
    receipt = work / "result.json"
    if receipt.is_file():
        return json.loads(receipt.read_text())
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)

    replay_app = modal.App.lookup("zerosearch-verifier")
    sandbox = modal.Sandbox.create(
        app=replay_app, image=base_image, gpu=replay_gpu,
        block_network=True, timeout=timeout_s + 180, cpu=6, memory=24576,
        volumes={
            config.DATA_MOUNT: data_vol.with_mount_options(read_only=True),
            config.WEIGHTS_MOUNT: weights_vol.with_mount_options(read_only=True),
        },
    )
    try:
        status, returncode = _replay_in_sandbox(sandbox, frozen, work, tiles, timeout_s)
    finally:
        sandbox.terminate()
    log = work / "run.log"
    seconds = time.time() - entered
    rate = 0.80 if replay_gpu == "L4" else 2.69
    result = {
        "status": status, "returncode": returncode, "work_dir": str(work),
        "stdout_tail": log.read_text(errors="replace")[-8000:] if log.exists() else "",
        "seconds": round(seconds, 1), "gpu": replay_gpu,
        "cost_usd": round(rate * seconds / 3600, 4),
    }
    receipt.write_text(json.dumps(result))
    private_vol.commit()
    return result


def _replay_in_sandbox(sandbox, frozen: Path, work: Path, tiles: list[str],
                       timeout_s: int) -> tuple[str, int]:
    with tempfile.TemporaryDirectory() as staging:
        archive = Path(staging) / "candidate.tar"
        with tarfile.open(archive, "w") as bundle:
            for source in frozen.iterdir():
                if source.name not in ("out", "run.log"):
                    bundle.add(source, arcname=source.name)
        sandbox.filesystem.copy_from_local(archive, "/tmp/candidate.tar")
    prepare = sandbox.exec(
        "python", "-c",
        'import pathlib, tarfile; pathlib.Path("/work/out").mkdir(parents=True); '
        'tarfile.open("/tmp/candidate.tar").extractall("/work", filter="data")',
        timeout=120,
    )
    if prepare.wait() != 0:
        return "invalid_snapshot", prepare.returncode
    tile_arg = ",".join(tiles)
    env = {
        "ZEROSEARCH_TILES": tile_arg, "DATA_DIR": config.DATA_MOUNT,
        "WORK_DIR": "/work", "HF_HOME": f"{config.WEIGHTS_MOUNT}/hf",
        "HF_HUB_OFFLINE": "1",
    }
    process = sandbox.exec(
        "sh", "-c", 'timeout -k 5 "$1" python run.py --tiles "$2" --work-dir /work > /tmp/run.log 2>&1',
        "replay", str(timeout_s), tile_arg, workdir="/work", env=env, timeout=timeout_s + 20,
    )
    rc = process.wait()
    for name, target in (("/tmp/run.log", work / "run.log"),
                         ("/work/out/splat.ply", work / "out" / "splat.ply"),
                         ("/work/out/cameras.json", work / "out" / "cameras.json")):
        try:
            sandbox.filesystem.copy_to_local(name, target)
        except SandboxFilesystemNotFoundError:
            target.unlink(missing_ok=True)
    if rc in (124, 137):
        return "timeout", rc
    return ("ok" if rc == 0 else "error"), rc


# ------------------------------------------------------ floors + render ----


@app.function(
    image=gpu_image,
    gpu=config.VERIFIER_GPU,
    volumes={
        RUNS_MOUNT: runs_vol,
        config.PRIVATE_MOUNT: private_vol,
        config.DATA_MOUNT: data_vol.with_mount_options(read_only=True),
    },
    timeout=1200,
    max_containers=4,
    scaledown_window=2,
)
def inspect_and_render(out_dir: str, tile_image_count: int, job_id: str,
                       poses: str = "fly", tile: str | None = None,
                       champion_dir: str | None = None,
                       min_fraction: float | None = None) -> dict:
    """Code floors + verifier-chosen flythrough render for one candidate out/.

    out_dir: ABSOLUTE path to the out/ dir (on /runs or /private). Saves
    frames + poses under /private/renders/<job_id>/.
    poses: "fly" (verifier flythrough) or "train" (debug: registered cams).
    tile: when given, also render [real|render] faithfulness pairs for a few
    registered cameras (real images pulled from the mounted tile tar).
    """
    import io
    import floors as floors_mod
    import numpy as np
    import render as render_mod
    from PIL import Image

    out_dir = Path(out_dir)
    private_vol.reload()
    if out_dir.is_relative_to(RUNS_MOUNT):
        runs_vol.reload()

    index = None
    if tile:
        index_path = Path(config.DATA_MOUNT) / "tiles" / f"{tile}.index.json"
        index = {Path(name).name for name in json.loads(index_path.read_text())}
    fl = floors_mod.check_floors(out_dir, tile_image_count, gps=_load_gps_mounted(), tile_images=index)
    result = {"floors": {k: fl[k] for k in ("ok", "failures", "stats")}}
    if not fl["ok"]:
        return result
    if min_fraction is not None and fl["stats"]["registered_fraction"] < min_fraction:
        return result

    cameras = json.loads((out_dir / "cameras.json").read_text())
    if index is not None:
        cameras = {Path(name).name: cam for name, cam in cameras.items() if Path(name).name in index}
    splat = render_mod.load_splat_ply(out_dir / "splat.ply")
    if poses == "train":
        poses, K = render_mod.train_poses(cameras, config.FLYTHROUGH_FRAMES)
    else:
        poses, K = render_mod.trajectory_poses(cameras, config.FLYTHROUGH_FRAMES)
    frames = render_mod.render_poses(splat, poses, K)
    st = render_mod.frames_stats(frames)
    result["render_stats"] = st
    if st["std"] < config.MIN_FRAME_STD or not (config.MIN_FRAME_MEAN <= st["mean"] <= config.MAX_FRAME_MEAN):
        result["floors"]["ok"] = False
        result["floors"]["failures"].append(f"render blank/flat: {st}")
        return result

    dest = Path(config.PRIVATE_MOUNT) / config.RENDERS_DIR / job_id
    dest.mkdir(parents=True, exist_ok=True)
    for i, fr in enumerate(frames):
        Image.fromarray(fr).save(dest / f"f{i:03d}.png")
    np.savez(dest / "poses.npz", poses=poses, K=K)

    # faithfulness pairs: real photo vs render at registered cameras
    n_pairs = 0
    if tile:
        import tarfile
        cams_list = [nm for nm in cameras]
        sel = cams_list[:: max(1, len(cams_list) // config.FAITHFUL_PAIRS)][
            : config.FAITHFUL_PAIRS]
        reals = {}
        tar_path = Path(config.DATA_MOUNT) / "tiles" / f"{tile}.tar"
        with tarfile.open(tar_path) as tf:
            for nm in sel:
                try:
                    reals[nm] = np.asarray(
                        Image.open(io.BytesIO(tf.extractfile(nm).read())).convert("RGB"),
                        dtype=np.uint8)
                except Exception:
                    continue
        pairs = render_mod.faithful_pairs(splat, cameras, reals, config.FAITHFUL_PAIRS)
        for i, pr in enumerate(pairs):
            Image.fromarray(pr).save(dest / f"pair{i}.png")
        n_pairs = len(pairs)

    private_vol.commit()
    result["frames"] = len(frames)
    result["pairs"] = n_pairs
    result["render_dir"] = str(dest)
    if champion_dir:
        result["ab"] = _render_matched_pair(splat, cameras, Path(champion_dir), dest)
        private_vol.commit()
    return result


def _render_matched_pair(candidate_splat, candidate_cameras: dict, champion_dir: Path, dest: Path) -> bool:
    import render as render_mod
    from PIL import Image

    champion_cameras = json.loads((champion_dir / "cameras.json").read_text())
    matched = render_mod.matched_poses(candidate_cameras, champion_cameras, config.AB_PAIRS)
    if matched is None:
        return False
    a_poses, b_poses, intrinsics = matched
    champion_splat = render_mod.load_splat_ply(champion_dir / "splat.ply")
    for prefix, splat, poses in (("a", candidate_splat, a_poses), ("b", champion_splat, b_poses)):
        for i, frame in enumerate(render_mod.render_poses(splat, poses, intrinsics)):
            Image.fromarray(frame).save(dest / f"ab_{prefix}{i:03d}.png")
    return True


@app.function(
    image=gpu_image,
    gpu="A100-80GB",
    volumes={RUNS_MOUNT: runs_vol,
             config.PRIVATE_MOUNT: private_vol,
             config.DATA_MOUNT: data_vol.with_mount_options(read_only=True),
             config.WEIGHTS_MOUNT: weights_vol},
    timeout=1200,
)
def debug_overfit(tile: str = "tile-0004", n_imgs: int = 8, iters: int = 800) -> dict:
    """Overfit a handful of views; can the train loop fit at all?"""
    import importlib.util
    import io
    import numpy as np
    import sys
    import torch
    from PIL import Image
    from gsplat import rasterization

    import shutil
    runs_vol.reload()
    shutil.copy(Path(RUNS_MOUNT) / "baseline" / "v0" / "run.py", "/root/baseline_run.py")
    spec = importlib.util.spec_from_file_location("baseline_run", "/root/baseline_run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, "/opt/vggt")
    spec.loader.exec_module(mod)
    mod.ITERS = iters

    names = mod.untar_tiles([tile], Path("/tmp/zs_overfit"))
    gps = mod.load_gps()
    subset = mod.gps_spread_subsample(names, gps, n_imgs)
    paths = [Path("/tmp/zs_overfit") / n for n in subset]
    ext, intr, wpts, conf, imgs = mod.run_vggt(paths)

    p, c, o, si = mod.init_gaussians(wpts, conf, imgs)

    # render pose 0 BEFORE training: is the init geometry/poses consistent?
    view0 = mod.w2c_viewmat(ext[0])
    K0 = torch.tensor(intr[0][None], dtype=torch.float32).cuda()
    N = p.shape[0]
    q0 = torch.tensor([[1.0, 0, 0, 0]], device="cuda").repeat(N, 1)
    s0 = torch.full((N, 3), si, device="cuda")
    pre, pre_alpha, _ = rasterization(
        means=p, quats=q0, scales=s0, opacities=torch.sigmoid(o),
        colors=c, viewmats=view0, Ks=K0, width=int(imgs.shape[2]),
        height=int(imgs.shape[1]), sh_degree=None)

    means, quats, scales_log, opac, rgb = mod.train_splat(ext, intr, imgs, p, c, o, si)

    # render at pose 0
    view = mod.w2c_viewmat(ext[0])
    K = torch.tensor(intr[0][None], dtype=torch.float32).cuda()
    render, alpha, _ = rasterization(
        means=means, quats=quats / quats.norm(dim=-1, keepdim=True),
        scales=torch.exp(scales_log), opacities=torch.sigmoid(opac),
        colors=rgb, viewmats=view, Ks=K, width=int(imgs.shape[2]),
        height=int(imgs.shape[1]), sh_degree=None)
    l1 = float((render[0] - torch.from_numpy(imgs[0]).float().cuda()).abs().mean())
    dest = Path(config.PRIVATE_MOUNT) / config.RENDERS_DIR / "debug-overfit"
    dest.mkdir(parents=True, exist_ok=True)
    Image.fromarray((pre[0].clamp(0, 1) * 255).byte().cpu().numpy()).save(dest / "init0.png")
    Image.fromarray((render[0].clamp(0, 1) * 255).byte().cpu().numpy()).save(dest / "r0.png")
    Image.fromarray((imgs[0].clip(0, 1) * 255).astype(np.uint8)).save(dest / "gt0.png")
    private_vol.commit()
    return {"final_l1": l1, "alpha_mean": float(alpha.mean()),
            "init_alpha_mean": float(pre_alpha.mean()),
            "init_render_mean": float(pre.mean()),
            "n_gauss": int(N),
            "cam0_center": (-ext[0, :3, :3].T @ ext[0, :3, 3]).tolist(),
            "pts_min": p.min(0).values.tolist(), "pts_max": p.max(0).values.tolist(),
            "opac_mean": float(torch.sigmoid(opac).mean()),
            "scale_med": float(torch.exp(scales_log).median()),
            "render_dir": str(dest)}


@app.function(
    image=gpu_image,
    gpu=config.VERIFIER_GPU,
    volumes={RUNS_MOUNT: runs_vol, config.PRIVATE_MOUNT: private_vol},
    timeout=1200,
    max_containers=2,
)
def debug_render(out_dir: str, job_id: str) -> dict:
    """Diagnose a flat render: splat stats + alpha coverage + frame w/o clamp."""
    import json as _json
    import numpy as np
    import render as render_mod
    import torch
    from PIL import Image
    from gsplat import rasterization

    out_dir = Path(out_dir)
    runs_vol.reload()
    splat = render_mod.load_splat_ply(out_dir / "splat.ply")
    cams = _json.loads((out_dir / "cameras.json").read_text())

    stats = {
        "n": int(splat["means"].shape[0]),
        "means_min": splat["means"].min(0).values.tolist(),
        "means_max": splat["means"].max(0).values.tolist(),
        "opac_sig_mean": float(torch.sigmoid(splat["opacities"]).mean()),
        "opac_sig_p95": float(torch.sigmoid(splat["opacities"]).quantile(0.95)),
        "scale_med": float(splat["scales"].median()),
        "scale_max": float(splat["scales"].max()),
    }

    name, cam = next(iter(cams.items()))
    c2w = render_mod.qvec_tvec_to_c2w(cam["qvec"], cam["tvec"])
    viewmat = torch.from_numpy(np.linalg.inv(c2w).astype(np.float32))[None].cuda()
    K = torch.tensor([[[cam["fx"], 0, cam["cx"]], [0, cam["fy"], cam["cy"]], [0, 0, 1]]],
                     dtype=torch.float32).cuda()
    render, alpha, info = rasterization(
        means=splat["means"], quats=splat["quats"] / splat["quats"].norm(dim=-1, keepdim=True),
        scales=splat["scales"], opacities=torch.sigmoid(splat["opacities"]),
        colors=splat["colors"], viewmats=viewmat, Ks=K,
        width=int(cam["w"]), height=int(cam["h"]), sh_degree=None)
    stats["alpha_mean"] = float(alpha.mean())
    stats["alpha_max"] = float(alpha.max())
    stats["render_mean"] = float(render.mean())
    print("DEBUG_STATS", _json.dumps(stats), flush=True)

    dest = Path(config.PRIVATE_MOUNT) / config.RENDERS_DIR / job_id
    dest.mkdir(parents=True, exist_ok=True)
    Image.fromarray((render[0].clamp(0, 1) * 255).byte().cpu().numpy()).save(dest / "raw.png")
    private_vol.commit()
    stats["render_dir"] = str(dest)
    return stats


# ----------------------------------------------------------------- hub -----


def _emit_event(kind: str, agent_id: str, payload: dict, exp_id: str | None = None,
                cost: float = 0.0) -> bool:
    """POST an event to the hub; degrades to logging if the token is unset."""
    token = os.environ.get("ZS_HUB_TOKEN") or os.environ.get("ZEROSEARCH_TOKEN")
    event = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "agent_id": agent_id,
        "parent_id": None,
        "kind": kind,
        "gpu_type": None,
        "gpu_count": 0,
        "cost_usd": cost,
        "payload": payload | ({"exp_id": exp_id} if exp_id else {}),
    }
    if not token:
        print(f"[hub-skip] {json.dumps(event)[:500]}")
        return False
    return _hub_post("/events", event)


def _hub_post(path: str, body: dict) -> bool:
    import requests

    url = os.environ.get("ZS_HUB_URL", config.HUB_URL)
    token = os.environ.get("ZS_HUB_TOKEN") or os.environ.get("ZEROSEARCH_TOKEN")
    try:
        response = requests.post(
            f"{url.rstrip('/')}{path}", json=body,
            headers={"X-Zerosearch-Token": token or ""}, timeout=15,
        )
        return response.ok
    except requests.RequestException as exc:
        print(f"[hub-error] {type(exc).__name__}")
        return False


ATTENTION_DEDUPE_S = 1800


def _attention(source: str, severity: str, message: str, fix: str) -> None:
    """Post an `attention` event (things only Steve can fix); dedupe 30 min."""
    try:
        state = _load_state()
        seen = state.setdefault("attention", {})
        key = f"{source}:{message[:80]}"
        if time.time() - seen.get(key, 0) < ATTENTION_DEDUPE_S:
            return
        seen[key] = time.time()
        _save_state(state)
        _emit_event("attention", "verifier",
                    {"source": source, "severity": severity,
                     "message": message, "fix": fix})
    except Exception as exc:
        print(f"[attention-fail] {exc}")


# --------------------------------------------------------------- state -----


def _load_state() -> dict:
    p = Path(config.PRIVATE_MOUNT) / config.STATE_PATH
    if p.exists():
        return json.loads(p.read_text())
    return {"champion": None, "elo": {}, "history": []}


def _save_state(state: dict) -> None:
    (Path(config.PRIVATE_MOUNT) / config.STATE_PATH).write_text(json.dumps(state, indent=2))
    private_vol.commit()


# --------------------------------------------------------------- verify ----


@app.function(
    image=cpu_image,
    volumes={RUNS_MOUNT: runs_vol, config.PRIVATE_MOUNT: private_vol},
    timeout=5400,
)
def seed_champion(agent_id: str = "baseline", exp_id: str = "v0",
                  max_tiles: int = 6) -> dict:
    """Champion 0: run <agent>/<exp>/run.py on every hidden tile via
    verify_exec (private outputs only), measure registered fraction, store
    fractions + renders privately, seed state.champion.

    Everything after that must beat max(0.30, 1.25 x champion fraction).
    """
    hidden = _hidden_tile_ids_mounted()[:max_tiles]
    if not hidden:
        return {"ok": False, "error": "no hidden tiles defined"}
    counts = _tile_image_counts(hidden)
    fractions, tile_outputs = {}, {}
    for i, tile in enumerate(hidden):
        vexp = f"{exp_id}--v{i}"
        work = str(Path(config.PRIVATE_MOUNT) / config.VERIFY_DIR / agent_id / vexp)
        if (Path(work) / "out" / "splat.ply").exists():
            res = {"status": "ok", "work_dir": work, "resumed": True}
        else:
            res = verify_exec.remote(agent_id, vexp, [tile], timeout_s=1700)
        if res.get("status") != "ok":
            return {"ok": False, "stage": "exec", "i": i,
                    "status": res.get("status"),
                    "stdout_tail": (res.get("stdout_tail") or "")[-400:]}
        work = res["work_dir"]
        tile_outputs[tile] = f"{work}/out"
        insp = inspect_and_render.remote(f"{work}/out", counts[tile],
                                         f"champ0--{agent_id}--{exp_id}--v{i}")
        stats = insp.get("floors", {}).get("stats", {})
        fractions[tile] = float(stats.get("registered_fraction", 0.0))
    private_vol.reload()
    state = _load_state()
    state["champion"] = {"exp_id": exp_id, "agent_id": agent_id,
                         "tile_outputs": tile_outputs, "rating": config.ELO_START,
                         "fractions": fractions}
    state.setdefault("fractions", {})[exp_id] = fractions
    _save_state(state)
    return {"ok": True, "tiles_seeded": len(tile_outputs)}


@app.function(
    image=cpu_image,
    volumes={RUNS_MOUNT: runs_vol.with_mount_options(read_only=True),
             config.PRIVATE_MOUNT: private_vol},
    secrets=[proxy_secret] + ([hub_secret] if _has_hub_secret else []),
    timeout=3600,
    max_containers=4,
)
def verify(agent_id: str, exp_id: str, judge: str = "panel",
           hidden_tiles: list[str] | None = None, max_tiles: int = 3,
           verify_timeout_s: int = 1700, retry_failed: bool = False) -> dict:
    """Freeze, verify and publish each exp_id once, including across restarts."""
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in (agent_id, exp_id)):
        return {"ok": False, "error": "invalid_id"}
    _tee_stdio(f"{config.PRIVATE_MOUNT}/verify_logs/{agent_id}-{exp_id}.stdout.log")
    try:
        private_vol.reload()
    except Exception as exc:
        # Setup crashed before any verdict: tell the hub so the job is retried
        # instead of sitting "queued" forever (05:5xZ incident).
        _hub_post(f"/verification/{exp_id}", {"status": "failed", "error": str(exc)[:300]})
        _attention("verifier", "warn", f"verify setup failed for {agent_id}/{exp_id}; hub will retry",
                   "check Modal verifier logs")
        raise
    cache = Path(config.PRIVATE_MOUNT) / "verify_results" / f"{exp_id}.json"
    existing = (json.loads(cache.read_text()) if cache.exists()
                else _load_state().get("verification_results", {}).get(exp_id))
    if existing:
        if agent_id != existing["agent_id"]:
            return {"ok": False, "error": "experiment belongs to another agent"}
        previous = existing["result"]
        if not (retry_failed and _retryable_verification(agent_id, exp_id, previous)):
            return _publish_verdict(agent_id, exp_id, previous)

    _hub_post(f"/verification/{exp_id}", {"status": "running"})
    state = modal.Dict.from_name("zerosearch-hub-state")
    launch_id = agent_id.partition("-")[0]
    launch = state.get(f"launch:{launch_id}", {})
    if state.get("killswitch", False) or time.time() >= launch.get("deadline", float("inf")):
        _hub_post(f"/verification/{exp_id}", {"status": "done", "outcome": "stopped"})
        return {"ok": False, "error": "launch stopped"}
    preflight = launch.get("preflight", False)
    runs_vol.reload()
    try:
        frozen = _freeze_experiment(agent_id, exp_id)
        if frozen is None:
            result = {"ok": True, "pass": False, "reason": "no_run_py"}
        else:
            result = _verify_impl(
                agent_id, exp_id, judge, hidden_tiles, 1 if preflight else max_tiles,
                min(verify_timeout_s, 600) if preflight else verify_timeout_s,
                "L4" if preflight else "A100-80GB",
                allow_promotion=not preflight,
            )
    except Exception as exc:
        print(f"verify {agent_id}/{exp_id} failed: {type(exc).__name__}", flush=True)
        _attention("verifier", "critical", f"verify failed for {agent_id}/{exp_id}",
                   "check Modal verifier logs and private verify detail")
        result = {"ok": False, "pass": False, "reason": "verify_failed"}
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_suffix(".tmp")
    temp.write_text(json.dumps({"agent_id": agent_id, "result": result}))
    temp.replace(cache)
    private_vol.commit()
    return _publish_verdict(agent_id, exp_id, result)


def _tee_stdio(log_path: str, every_s: float = 30.0) -> None:
    """Mirror container stdout/stderr into a private-volume file — modal app
    logs are the only other copy and they die with the app."""
    # Write to local disk and copy onto the volume periodically: a file held open on
    # private_vol makes every private_vol.reload() fail ("open files preventing the
    # operation"), which crashed verify (05:5xZ).
    import shutil
    local_path = Path("/tmp/verify_logs") / Path(log_path).name
    try:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        fh = open(local_path, "a", buffering=1)
    except Exception:
        return

    def _sync() -> None:
        shutil.copyfile(local_path, log_path)
        private_vol.commit()

    class _Tee:
        def __init__(self, orig):
            self.orig = orig
            self.last = 0.0

        def write(self, s):
            try:
                fh.write(s)
                if time.time() - self.last > every_s:
                    self.last = time.time()
                    _sync()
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


def _publish_verdict(agent_id: str, exp_id: str, result: dict) -> dict:
    payload = {**{key: result.get(key) for key in ("pass", "rating", "reason")},
               "beats_champion": result.get("beats_champion", False)}
    for _ in range(3):
        if not _emit_event("verdict", agent_id, payload, exp_id, result.get("verify_cost_usd", 0.0)):
            continue
        if result.get("promoted"):
            if not _emit_event("promoted", agent_id, {}, exp_id):
                continue
        _hub_post(f"/verification/{exp_id}", {"status": "done"})
        return result
    return {**result, "published": False}


def _retryable_verification(agent_id: str, exp_id: str, result: dict) -> bool:
    reason = result.get("reason")
    if reason == "verify_failed":
        return result.get("ok") is False
    if reason != "rerun_failed:error":
        return False
    detail = Path(config.PRIVATE_MOUNT) / "verify_detail" / agent_id / f"{exp_id}.json"
    if not detail.is_file():
        return False
    failure = json.loads(detail.read_text()).get("rerun_failed") or {}
    # A completed replay always has a stdout tail (possibly empty). An absent
    # tail means the wrapper could not retrieve any replay output.
    return failure.get("status") == "error" and failure.get("stderr_tail") is None


def _champion_tile_output(champion: dict, tile: str) -> str | None:
    output = champion.get("tile_outputs", {}).get(tile)
    if output:
        return output
    # Legacy champions stored the first output and fractions in replay order.
    first = champion.get("out_dir")
    fractions = list(champion.get("fractions", {}))
    if not first or tile not in fractions:
        return None
    first_dir = Path(first)
    run, separator, index = first_dir.parent.name.rpartition("--v")
    if not separator or index != "0":
        return None
    output = first_dir.parent.parent / f"{run}--v{fractions.index(tile)}" / "out"
    return str(output) if (output / "splat.ply").is_file() and (output / "cameras.json").is_file() else None


def _judge_attention() -> None:
    """Drain judge endpoint auth/credit errors -> `attention` events."""
    import judge as judge_mod
    for endpoint, status, snippet in judge_mod.drain_attention_errors():
        _attention(
            f"judge:{endpoint}", "critical",
            f"judge endpoint {endpoint} HTTP {status}: {snippet[:100]}",
            "check modal-shared-endpoints dashboard / proxy token secret",
        )


def _verify_stage(agent_id: str, exp_id: str, stage: str, status: str,
                  *, tile_index: int | None = None, seconds: float | None = None) -> None:
    payload = {"stage": stage, "status": status}
    if tile_index is not None:
        payload["tile_index"] = tile_index
    if seconds is not None:
        payload["seconds"] = round(seconds, 1)
    _emit_event("verify_stage", agent_id, payload, exp_id)


def _wait_verify_stage(call, agent_id: str, exp_id: str, stage: str, tile_index: int) -> dict:
    started = time.monotonic()
    _verify_stage(agent_id, exp_id, stage, "running", tile_index=tile_index)
    while True:
        try:
            result = call.get(timeout=STAGE_HEARTBEAT_S)
        except FunctionTimeoutError:
            result = {"status": "timeout"}
        except (TimeoutError, ModalTimeoutError):
            _verify_stage(agent_id, exp_id, stage, "running", tile_index=tile_index,
                          seconds=time.monotonic() - started)
            continue
        except Exception as exc:
            print(f"verify {exp_id} {stage} {tile_index}: {type(exc).__name__}: {exc}", flush=True)
            result = {"status": "error"}
        status = "failed" if result.get("status", "ok") != "ok" else "done"
        _verify_stage(agent_id, exp_id, stage, status, tile_index=tile_index,
                      seconds=time.monotonic() - started)
        return result


@app.function(
    image=cpu_image,
    secrets=[hub_secret] if _has_hub_secret else [],
    timeout=3450,
    max_containers=MAX_PARALLEL_TILES,
)
def verify_tile(agent_id: str, exp_id: str, tile: str, tile_index: int,
                tile_image_count: int, min_fraction: float, champion_dir: str | None,
                verify_timeout_s: int, replay_gpu: str) -> dict:
    """Each pipeline uses at most one GPU at a time, including across candidates."""
    vexp = f"{exp_id}--v{tile_index}"
    replay = verify_exec.spawn(
        agent_id, vexp, [tile], timeout_s=verify_timeout_s, replay_gpu=replay_gpu,
    )
    res = _wait_verify_stage(replay, agent_id, exp_id, "replay", tile_index)
    if res.get("status") != "ok":
        return {"replay": res}
    job_id = f"{agent_id}--{exp_id}--{tile}"
    render = inspect_and_render.spawn(
        f'{res["work_dir"]}/out', tile_image_count, job_id,
        tile=tile, champion_dir=champion_dir, min_fraction=min_fraction,
    )
    insp = _wait_verify_stage(render, agent_id, exp_id, "render", tile_index)
    return {"replay": res, "inspection": insp}


def _verify_impl(agent_id: str, exp_id: str, judge: str,
                 hidden_tiles: list[str] | None, max_tiles: int,
                 verify_timeout_s: int, replay_gpu: str, allow_promotion: bool) -> dict:
    """verify(agent_id, exp_id): re-run on hidden tiles, floors, render, judge.

    Returns the verdict summary and keeps tile details on the private volume.
    """
    import judge as judge_mod
    panel = (
        dict(config.JUDGE_ENDPOINTS)
        if judge == "panel"
        else {judge: config.JUDGE_ENDPOINTS[judge]}
    )
    started = time.time()
    hidden = (hidden_tiles or _hidden_tile_ids_mounted())[:max_tiles]
    if not hidden:
        return {"ok": False, "pass": False, "reason": "no_hidden_tiles"}

    tile_image_counts = _tile_image_counts(hidden)
    champion = _load_state().get("champion")
    champ_fracs = (champion or {}).get("fractions") or {}
    thresholds = {
        tile: max(config.MIN_FRACTION_PASS, config.FRACTION_VS_CHAMPION * champ_fracs.get(tile, 0.0))
        for tile in hidden
    }
    _verify_stage(agent_id, exp_id, "tiles", "queued")
    calls = [
        verify_tile.spawn(
            agent_id, exp_id, tile, i, tile_image_counts[tile], thresholds[tile],
            _champion_tile_output(champion, tile) if champion else None,
            verify_timeout_s, replay_gpu,
        )
        for i, tile in enumerate(hidden)
    ]
    evidence = [call.get() for call in calls]
    private_vol.reload()
    verify_cost = sum(result["replay"].get("cost_usd", 0.0) for result in evidence)
    for i, result in enumerate(evidence):
        res = result["replay"]
        if res.get("status") == "ok":
            continue
        _write_verify_detail(agent_id, exp_id, {"rerun_failed": {
            "hidden_idx": i, "status": res.get("status"),
            "stderr_tail": res.get("stdout_tail")}})
        _verify_stage(agent_id, exp_id, "tiles", "failed")
        return {"ok": True, "pass": False, "stage": "rerun",
                "reason": f"rerun_failed:{res.get('status', 'error')}",
                "verify_cost_usd": round(verify_cost, 4)}
    if any(result["inspection"].get("status", "ok") != "ok" for result in evidence):
        _verify_stage(agent_id, exp_id, "tiles", "failed")
        return {"ok": False, "pass": False, "stage": "render", "reason": "verify_failed",
                "verify_cost_usd": round(verify_cost, 4)}
    _verify_stage(agent_id, exp_id, "tiles", "done")
    _verify_stage(agent_id, exp_id, "judge", "running")
    tile_results = {}
    all_pass = True
    ab_wins, ab_n, compared_tiles = 0, 0, 0
    cand_fracs = {}

    for tile, result in zip(hidden, evidence):
        thr = thresholds[tile]
        insp = result["inspection"]
        if not insp["floors"]["ok"]:
            tile_results[tile] = {"pass": False, "floors": insp["floors"]}
            all_pass = False
            continue

        frac = float(insp["floors"].get("stats", {}).get("registered_fraction", 0.0))
        cand_fracs[tile] = frac
        if frac < thr:
            tile_results[tile] = {"pass": False, "below_baseline": True,
                                  "fraction": frac, "threshold": round(thr, 4)}
            all_pass = False
            continue

        frames = _load_pngs(insp["render_dir"], config.JUDGE_FRAMES)
        checklist = judge_mod.judge_checklist(frames, panel)
        pairs = _load_pngs(insp["render_dir"], config.JUDGE_FRAMES, pattern="pair*.png")
        faithful = judge_mod.judge_faithful(pairs, panel) if pairs else {"pass": False, "n": 0}
        champ_cmp = None
        if insp.get("ab"):
            a_frames = _load_pngs(insp["render_dir"], config.AB_PAIRS, pattern="ab_a*.png")
            b_frames = _load_pngs(insp["render_dir"], config.AB_PAIRS, pattern="ab_b*.png")
            champ_cmp = judge_mod.judge_ab(a_frames, b_frames, panel)
            ab_wins += champ_cmp["wins"]
            ab_n += champ_cmp["n_votes"]
            compared_tiles += bool(champ_cmp["n_votes"])
        tile_results[tile] = {
            "pass": bool(checklist["pass"]) and bool(faithful["pass"]),
            "floors": insp["floors"],
            "fraction": frac,
            "checklist": checklist["questions"],
            "faithful": faithful,
            "ab": champ_cmp,
        }
        all_pass = all_pass and bool(tile_results[tile]["pass"])
        _judge_attention()  # judge endpoint auth/credit errors -> Steve

    beats_champion = compared_tiles == len(hidden) and ab_wins > ab_n / 2
    _judge_attention()
    _verify_stage(agent_id, exp_id, "judge", "done")
    verdict_pass = bool(all_pass)
    private_vol.reload()
    state = _load_state()
    state.setdefault("fractions", {})[exp_id] = cand_fracs

    # 4) Elo + champion bookkeeping. Promotion only on A-vs-B majority.
    elo = state.setdefault("elo", {})
    ra = elo.get(exp_id, config.ELO_START)
    if champion and ab_n:
        rb = elo.get(champion["exp_id"], config.ELO_START)
        score = ab_wins / ab_n
        ra, rb = judge_mod.elo_update(ra, rb, score, k=config.ELO_K)
        elo[champion["exp_id"]] = rb
    elo[exp_id] = ra
    promoted = verdict_pass and beats_champion and allow_promotion and state.get("champion") == champion
    if promoted:
        state["champion"] = {"exp_id": exp_id, "agent_id": agent_id,
                             "tile_outputs": {tile: f'{result["replay"]["work_dir"]}/out'
                                              for tile, result in zip(hidden, evidence)},
                             "rating": ra,
                             "fractions": cand_fracs}
    state["history"].append({"t": time.time(), "agent_id": agent_id, "exp_id": exp_id,
                             "pass": verdict_pass, "rating": ra})
    # full detail (hidden tile ids, judge answers, stderr) -> private volume ONLY
    _write_verify_detail(agent_id, exp_id, {
        "pass": verdict_pass, "beats_champion": bool(beats_champion),
        "rating": ra, "verify_cost_usd": round(verify_cost, 4),
        "tiles": tile_results,
        "judge_replies": judge_mod.drain_replies(),
    })

    result = {
        "ok": True,
        "pass": verdict_pass,
        "beats_champion": bool(beats_champion),
        "promoted": promoted,
        "rating": ra,
        "reason": None if verdict_pass else _reason_code(tile_results),
        "verify_cost_usd": round(verify_cost, 4),
        "seconds": round(time.time() - started, 1),
    }
    state.setdefault("verification_results", {})[exp_id] = {"agent_id": agent_id, "result": result}
    _save_state(state)
    return result


def _reason_code(tile_results: dict) -> str:
    """First failure as an agent-safe code (never a tile id)."""
    for r in tile_results.values():
        fails = (r.get("floors") or {}).get("failures") or []
        if fails:
            f = fails[0]
            if "splat" in f:
                return "floor_failed:splat"
            if "registered" in f:
                return "floor_failed:registered_fraction"
            if "camera" in f or "render" in f:
                return "floor_failed:degenerate_cameras"
            return "floor_failed"
        if r.get("below_baseline"):
            return "below_baseline"
        if r.get("checklist") is not None and not r.get("pass"):
            return "judge_failed"
    return "failed"


def _write_verify_detail(agent_id: str, exp_id: str, detail: dict) -> None:
    """Persist full verify detail on the verifier-only volume."""
    p = Path(config.PRIVATE_MOUNT) / "verify_detail" / agent_id / f"{exp_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(detail, indent=2, default=str))
    private_vol.commit()


def _load_gps_mounted() -> dict:
    """image_id -> (lat, lon) from the mounted data volume."""
    p = Path(config.DATA_MOUNT) / "coordinates" / "download_metadata.json"
    if not p.exists():
        return {}
    meta = json.loads(p.read_text())
    return {
        image_id: (float(c["lat"]), float(c["lon"]))
        for image_id, c in meta["downloaded_ids"].items()
    }


def _tile_image_counts(tile_ids: list[str]) -> dict:
    import tarfile

    counts = {}
    for tid in tile_ids:
        data = b"".join(data_vol.read_file(f"tiles/{tid}.index.json"))
        counts[tid] = len(json.loads(data))
    return counts


def _load_pngs(render_dir: str, n: int, pattern: str = "f*.png") -> list:
    import numpy as np
    from PIL import Image

    paths = sorted(Path(render_dir).glob(pattern))
    if not paths:
        return []
    step = max(1, len(paths) // n)
    sel = paths[::step][:n]
    frames = []
    for path in sel:
        # Load inside the with-block: a lazily opened image keeps its file handle on
        # the private volume, which blocks reload()/commit() ("open files preventing
        # the operation").
        with Image.open(path) as image:
            frames.append(np.asarray(image.convert("RGB")))
    return frames


# --------------------------------------------------------------- debug -----


@app.function(image=cpu_image, secrets=[proxy_secret])
def test_llm(prompt: str = "Answer only YES or NO: is the sky blue?") -> dict:
    import judge as judge_mod
    import requests

    out = {}
    for name, ep in config.JUDGE_ENDPOINTS.items():
        body = {
            "model": ep,
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
            "max_tokens": 64,
            "temperature": 0,
        }
        try:
            r = requests.post(
                f"{judge_mod.INFERENCE_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {judge_mod._auth()}"},
                json=body,
                timeout=60,
            )
            out[name] = {"status": r.status_code, "body": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:400]}
        except Exception as exc:
            out[name] = {"error": str(exc)}
    return out


@app.function(image=cpu_image, volumes={config.PRIVATE_MOUNT: private_vol})
def show_state() -> dict:
    return _load_state()


# ------------------------------------------------------------- baseline ----


@app.function(
    image=cpu_image,
    volumes={RUNS_MOUNT: runs_vol},
)
def stage_baseline(version: str = "v0") -> dict:
    """Copy the packaged baseline run.py to zerosearch-runs as a candidate."""
    dest = Path(RUNS_MOUNT) / "baseline" / version
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "run.py").write_bytes(Path("/opt/stage/run.py").read_bytes())
    runs_vol.commit()
    return {"staged": f"baseline/{version}/run.py"}


@app.local_entrypoint()
def main(tile: str = "tile-0000", pick: bool = False, llm: bool = False,
         baseline: bool = False) -> None:
    if llm:
        print(test_llm.remote())
        return
    if pick:
        print(pick_tiles.remote())
        return
    if baseline:
        print(stage_baseline.remote())
        res = exec_run_py.remote("baseline", "v0", [tile])
        print("RC:", res["returncode"], res["status"])
        print(res["stdout_tail"])
        print(res["stderr_tail"])
        if res["returncode"] == 0:
            insp = inspect_and_render.remote("/runs/baseline/v0/out", 562, f"dev-baseline--{tile}")
            print(json.dumps(insp, indent=2)[:3000])
        return
    print("pass --llm, --pick, or --baseline")
