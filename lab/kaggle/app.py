"""zslab-kaggle: the Kaggle bridge for the lab's Kaggle competitions.

    uv run --with modal modal deploy lab/kaggle/app.py
    uv run --with modal modal run lab/kaggle/app.py::download \
        --competition mesogeos-plus-one

Competitions are addressed by short name (`siclink`, `meditwin`) or by their
raw Kaggle slug; SiClink is the default.

Two things live here:

  - `download(competition)`: pulls every competition file into
    `/runs/lab-data/<short name>/` on the `zerosearch-runs` volume and writes a
    README with each file's size, array shapes/dtypes and the submission format.
  - an ASGI endpoint (auth header `X-Zerosearch-Token`, secret
    `zerosearch-token`) so lab sandboxes can spend their scarce Kaggle
    submissions:
        POST /submit {agent_id, path, message, competition?} ->
             {ok, public_score, status, submissions_left_today}
        GET  /submissions?competition=<slug>  -> our submissions with scores
    The daily cap is Kaggle's real `maxDailySubmissions` per competition (read
    from the competition metadata, stored per competition in
    `zslab-kaggle-state`), one is kept in reserve, and every submission posts a
    `kaggle_submission` event to the lab hub `POST /events`.

Auth uses the `kaggle-api` secret (`KAGGLE_API_TOKEN`); the token is never
printed. The `kaggle` package needs `six`, which it does not declare.
"""

import os

import modal

APP_NAME = "zslab-kaggle"
HUB_APP_NAME = "zslab-hub"
RUNS_VOLUME_NAME = "zerosearch-runs"
STATE_DICT_NAME = "zslab-kaggle-state"
RUNS_MOUNT = "/runs"
DATA_ROOT = f"{RUNS_MOUNT}/lab-data"
COMPETITIONS = {
    "siclink": "siclink-mouse-visual-reconstruction-bci-challenge",
    "meditwin": "mesogeos-plus-one",
    "motorimagery": "low-cost-motor-imagery-decoding-for-rehab",
}
DEFAULT_COMPETITION = "siclink"

# Kaggle's real maxDailySubmissions is read at submit time and cached per
# competition in the state Dict; this is only the fallback (SiClink allows
# 1/day, MeDiTwin 5/day).
FALLBACK_DAILY_CAP = 1
RESERVED_SUBMISSIONS = 1

SCORE_POLL_SECONDS = 20
SCORE_TIMEOUT_S = 900
SUBMIT_LOCK_LEASE_S = 120
SUBMIT_LOCK_WAIT_S = 60
MAX_SUBMISSION_BYTES = 1024 * 1024 * 1024
HISTORY_LIMIT = 300
HUB_POST_TIMEOUT_S = 10
README_NAME = "README.md"

app = modal.App(APP_NAME)
runs_volume = modal.Volume.from_name(RUNS_VOLUME_NAME, create_if_missing=True, version=2)
state = modal.Dict.from_name(STATE_DICT_NAME, create_if_missing=True)

kaggle_image = (
    modal.Image.debian_slim(python_version="3.12")
    # six is imported by kaggle's upload_file model but not declared.
    .uv_pip_install("kaggle", "numpy", "pandas", "six", "pillow")
)
api_image = kaggle_image.uv_pip_install("fastapi[standard]")

kaggle_secret = modal.Secret.from_name("kaggle-api")
token_secret = modal.Secret.from_name("zerosearch-token")


def _kaggle():
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    return api


def _short_name(slug: str) -> str:
    for name, known in COMPETITIONS.items():
        if known == slug:
            return name
    return slug


def _known_competition(value: str | None) -> str | None:
    """Short name (`siclink`) or raw Kaggle slug -> raw slug, or None."""
    text = (value or DEFAULT_COMPETITION).strip()
    if text in COMPETITIONS:
        return COMPETITIONS[text]
    if text in COMPETITIONS.values():
        return text
    return None


def _resolve_competition(competition: str | None) -> str:
    slug = _known_competition(competition)
    if slug is None:
        raise ValueError(f"unknown competition {competition!r}; known: {sorted(COMPETITIONS)}")
    return slug


def _data_dir(slug: str) -> str:
    return f"{DATA_ROOT}/{_short_name(slug)}"


def _hub_url() -> str:
    url = os.environ.get("ZSLAB_HUB_URL") or _sget("hub_url", None)
    if url:
        return str(url).rstrip("/")
    try:
        return modal.Function.from_name(HUB_APP_NAME, "api").get_web_url().rstrip("/")
    except Exception:
        return ""


def _sget(key, default):
    try:
        return state[key] if key in state else default
    except Exception:
        return default


def _sset(key, value) -> None:
    try:
        state[key] = value
    except Exception:
        pass


def _post_event(ev: dict) -> bool:
    import json
    import urllib.request

    hub = _hub_url()
    if not hub:
        print(f"hub event skipped (no hub url): {ev.get('kind')}", flush=True)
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
        return False


# ---- cap accounting --------------------------------------------------------

def _today() -> str:
    import time

    return time.strftime("%Y-%m-%d", time.gmtime())  # Kaggle resets at 00:00 UTC


def _used_today(slug: str) -> int:
    return int(_sget(f"subs:{slug}:{_today()}", 0))


def _daily_cap(api, slug: str) -> int:
    """Kaggle's real per-day submission limit, cached per competition."""
    cached = _sget(f"daily_cap:{slug}", 0)
    if cached:
        return int(cached)
    try:
        resp = api.competitions_list(search=slug)
        for comp in getattr(resp, "competitions", []):
            if slug in str(getattr(comp, "ref", "")):
                cap = int(getattr(comp, "maxDailySubmissions", None)
                          or getattr(comp, "_max_daily_submissions", 0) or 0)
                if cap > 0:
                    _sset(f"daily_cap:{slug}", cap)
                    return cap
    except Exception as exc:
        print(f"daily cap lookup failed for {slug}: {exc}", flush=True)
    return FALLBACK_DAILY_CAP


def _submission_limit(cap: int) -> int:
    """How many submissions we may spend today.

    One is always kept in reserve when the cap allows it. With Kaggle's cap of
    1 a reserve would mean never submitting at all, so the single submission
    is spendable and the counter still blocks a second one.
    """
    if cap <= RESERVED_SUBMISSIONS:
        return cap
    return cap - RESERVED_SUBMISSIONS


def _left_today(cap: int, slug: str) -> int:
    return max(0, cap - _used_today(slug))


def _acquire_lock(slug: str) -> bool:
    """Short lease lock in the Dict so concurrent submits cannot overspend."""
    import time

    key = f"submit_lock:{slug}"
    deadline = time.time() + SUBMIT_LOCK_WAIT_S
    while time.time() < deadline:
        now = time.time()
        current = _sget(key, None)
        if current and current.get("expires", 0) > now:
            time.sleep(1)
            continue
        try:
            if state.put(key, {"expires": now + SUBMIT_LOCK_LEASE_S},
                         skip_if_exists=False):
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def _release_lock(slug: str) -> None:
    try:
        state.pop(f"submit_lock:{slug}")
    except Exception:
        pass


# ---- submissions -----------------------------------------------------------

def _field(sub, name: str):
    if isinstance(sub, dict):
        return sub.get(name)
    return getattr(sub, name, None)


def _find_submission(submissions, message: str, file_name: str):
    """The newest submission that is ours (same description or file name)."""
    for sub in submissions or []:
        if _field(sub, "description") == message or _field(sub, "fileName") == file_name:
            return sub
    return None


def _wait_for_score(api, slug: str, message: str, file_name: str) -> dict:
    import time

    deadline = time.time() + SCORE_TIMEOUT_S
    while time.time() < deadline:
        subs = api.competition_submissions(slug)
        sub = _find_submission(subs, message, file_name)
        if sub is not None:
            status = str(_field(sub, "status") or "")
            if status.lower() in ("complete", "error", "failed"):
                return {"status": status,
                        "public_score": _field(sub, "publicScore"),
                        "private_score": _field(sub, "privateScore")}
        time.sleep(SCORE_POLL_SECONDS)
    return {"status": "pending", "public_score": None}


def _record(slug: str, entry: dict) -> None:
    key = f"history:{slug}"
    history = _sget(key, []) or []
    history.append(entry)
    _sset(key, history[-HISTORY_LIMIT:])


# ---- download --------------------------------------------------------------

def _describe_npz(path) -> list[str]:
    import numpy as np

    lines = []
    try:
        with np.load(path, allow_pickle=True) as data:
            for key in data.files:
                arr = data[key]
                lines.append(f"    - `{key}`: shape {arr.shape}, dtype {arr.dtype}")
    except Exception as exc:
        lines.append(f"    - (could not read npz: {exc})")
    return lines


def _describe_npy(path) -> list[str]:
    import numpy as np

    try:
        arr = np.load(path, allow_pickle=True)
        return [f"    - shape {arr.shape}, dtype {arr.dtype}"]
    except Exception as exc:
        return [f"    - (could not read npy: {exc})"]


def _describe_csv(path) -> list[str]:
    lines = []
    try:
        with open(path, errors="replace") as handle:
            header = handle.readline().strip()
            first = handle.readline().strip()
            rows = 1 + sum(1 for _ in handle)
        lines.append(f"    - header: `{header[:400]}`")
        if first:
            lines.append(f"    - first row: `{first[:400]}`")
        lines.append(f"    - rows (excluding header): {rows}")
    except Exception as exc:
        lines.append(f"    - (could not read csv: {exc})")
    return lines


def _describe_json(path) -> list[str]:
    import json

    try:
        data = json.loads(path.read_text())
    except Exception as exc:
        return [f"    - (could not read json: {exc})"]
    if isinstance(data, dict):
        return [f"    - keys: {sorted(data)[:40]}"]
    if isinstance(data, list):
        return [f"    - list of {len(data)} items"]
    return [f"    - {type(data).__name__}: {str(data)[:300]}"]


def _describe_text(path) -> list[str]:
    try:
        text = path.read_text(errors="replace")
    except Exception as exc:
        return [f"    - (could not read: {exc})"]
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    head = "\n".join(f"      {line[:300]}" for line in lines[:40])
    return [f"    - {len(lines)} non-empty lines; first lines:", "```", head, "```"]


def _describe_file(path) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".npz":
        return _describe_npz(path)
    if suffix == ".npy":
        return _describe_npy(path)
    if suffix == ".csv":
        return _describe_csv(path)
    if suffix == ".json":
        return _describe_json(path)
    if suffix in (".md", ".txt", ".py", ".yaml", ".yml", ".cfg", ".toml"):
        return _describe_text(path)
    return []


def _write_readme(data_root, slug: str) -> str:
    from pathlib import Path

    files = sorted(p for p in Path(data_root).rglob("*") if p.is_file()
                   and p.name != README_NAME)
    total = sum(p.stat().st_size for p in files)
    out = [
        f"# Competition data ({slug})",
        "",
        f"Source: https://www.kaggle.com/competitions/{slug}",
        f"Downloaded to `{_data_dir(slug)}` on the `zerosearch-runs` volume.",
        f"{len(files)} files, {total / 1024 / 1024:.2f} MiB total.",
        "",
        "## Files",
        "",
    ]
    for path in files:
        rel = path.relative_to(data_root).as_posix()
        out.append(f"### `{rel}` ({path.stat().st_size} bytes)")
        description = _describe_file(path)
        out.extend(description or ["    - (binary or unparsed file)"])
        out.append("")
    sample = [p for p in files if "sample_submission" in p.name.lower()]
    out.extend(["## Sample submission", ""])
    if sample:
        for path in sample:
            out.append(f"`{path.relative_to(data_root).as_posix()}`:")
            out.extend(_describe_file(path) or ["    - (unparsed)"])
            out.append("")
    else:
        out.append("No file named `sample_submission` was shipped; the format is "
                   "described in the competition README above.")
    text = "\n".join(out) + "\n"
    (Path(data_root) / README_NAME).write_text(text)
    return text


def _unzip_archives(target) -> list[str]:
    """kaggle 2.x leaves the archive compressed; extract every zip and drop it."""
    import zipfile

    extracted = []
    for archive in sorted(target.glob("*.zip")):
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(target)
        extracted.append(archive.name)
        archive.unlink()
    return extracted


@app.function(
    image=kaggle_image,
    volumes={RUNS_MOUNT: runs_volume},
    secrets=[kaggle_secret],
    timeout=1800,
)
def download(competition: str = DEFAULT_COMPETITION) -> dict:
    from pathlib import Path

    slug = _resolve_competition(competition)
    api = _kaggle()
    target = Path(_data_dir(slug))
    target.mkdir(parents=True, exist_ok=True)
    api.competition_download_files(slug, path=str(target), force=True, quiet=False)
    extracted = _unzip_archives(target)
    readme = _write_readme(target, slug)
    runs_volume.commit()
    files = sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file())
    return {"competition": slug, "dir": str(target), "files": len(files),
            "extracted": extracted, "readme_chars": len(readme)}


SICLINK_DATA_DIR = _data_dir(COMPETITIONS["siclink"])
OFFICIAL_DATA = f"{SICLINK_DATA_DIR}/siclink_chinese_character_decoding_dataset"
ADAPTER_DIR = f"{SICLINK_DATA_DIR}/kaggle_submission_adapter/kaggle_submission_adapter"
BASELINE_DIR = f"{SICLINK_DATA_DIR}/baseline"
BASELINE_BIN_MS = 25
BASELINE_RIDGE = 10.0


def _counts(path, entry, bin_ms: int, sample_rate_hz: int, window_ms: int):
    """Per-sample average spike counts, one column per (unit, time bin)."""
    import numpy as np

    samples_per_bin = int(sample_rate_hz * bin_ms / 1000)
    n_bins = -(-window_ms // bin_ms)
    with np.load(path, allow_pickle=False) as data:
        sample_ids = data["sample_ids"]
        group_ptr = data["group_ptr"]
        trial_ptr = data["trial_ptr"]
        spike_samples = data["spike_samples"]
        unit_index = data["unit_index"]
        targets = data["target"] if "target" in data else None
    n_units = entry["n_units"]
    n_samples = len(sample_ids)
    trials_per_sample = np.diff(group_ptr)
    trial_sample = np.repeat(np.arange(n_samples), trials_per_sample)
    sample_index = np.repeat(trial_sample, np.diff(trial_ptr))
    time_bins = spike_samples // samples_per_bin
    flat = (sample_index * n_units + unit_index) * n_bins + time_bins
    counts = np.bincount(flat, minlength=n_samples * n_units * n_bins)
    counts = counts.reshape(n_samples, n_units * n_bins).astype(np.float32)
    counts /= np.maximum(trials_per_sample, 1)[:, None]
    return sample_ids, counts, targets


@app.function(
    image=kaggle_image,
    volumes={RUNS_MOUNT: runs_volume},
    timeout=1800,
)
def baseline() -> dict:
    """A tiny real baseline: per-mouse ridge regression from spike counts to pixels.

    Writes the PNG zip and the Kaggle-format `kaggle_submission.zip` under
    /runs/lab-data/siclink/baseline/ so it can be sent through POST /submit.
    """
    import io
    import json
    import sys
    import zipfile
    from pathlib import Path

    import numpy as np
    from PIL import Image

    catalog = json.loads((Path(OFFICIAL_DATA) / "catalog.json").read_text())
    rate, window = catalog["sample_rate_hz"], catalog["window_ms"]
    blocks = catalog["blocks"]
    with np.load(Path(OFFICIAL_DATA) / "train" / "pictures.npz") as data:
        images = data["images"]

    train = {}
    for entry in blocks:
        if entry["split"] != "train":
            continue
        _, counts, targets = _counts(Path(OFFICIAL_DATA) / entry["path"], entry,
                                    BASELINE_BIN_MS, rate, window)
        bucket = train.setdefault(entry["mouse"], [[], []])
        bucket[0].append(counts)
        bucket[1].append(images[targets].reshape(len(targets), -1).astype(np.float32))

    models = {}
    for mouse, (xs, ys) in train.items():
        x = np.concatenate(xs)
        y = np.concatenate(ys)
        mean_x, mean_y = x.mean(axis=0), y.mean(axis=0)
        centered = x - mean_x
        scale = centered.std(axis=0) + 1e-6
        centered /= scale
        gram = centered.T @ centered + BASELINE_RIDGE * np.eye(centered.shape[1])
        weights = np.linalg.solve(gram, centered.T @ (y - mean_y))
        models[mouse] = (mean_x, scale, mean_y, weights)
        print(f"{mouse}: ridge {centered.shape[1]} features -> {weights.shape[1]} pixels "
              f"from {len(x)} trials", flush=True)

    out = Path(BASELINE_DIR)
    out.mkdir(parents=True, exist_ok=True)
    png_zip = out / "submission.zip"
    ids_written = 0
    with zipfile.ZipFile(png_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for entry in blocks:
            if entry["split"] != "test":
                continue
            mean_x, scale, mean_y, weights = models[entry["mouse"]]
            ids, counts, _ = _counts(Path(OFFICIAL_DATA) / entry["path"], entry,
                                    BASELINE_BIN_MS, rate, window)
            predicted = ((counts - mean_x) / scale) @ weights + mean_y
            pixels = np.clip(predicted, 0, 255).reshape(len(ids), 64, 64).astype(np.uint8)
            for sample_id, image in zip(ids, pixels):
                buffer = io.BytesIO()
                Image.fromarray(image, mode="L").save(buffer, format="PNG")
                bundle.writestr(f"{entry['task']}/{sample_id}.png", buffer.getvalue())
                ids_written += 1

    # The official adapter validates the 30,200 ids and packs submission.csv.
    sys.path.insert(0, ADAPTER_DIR)
    from convert_to_kaggle import convert

    kaggle_zip = out / "kaggle_submission.zip"
    if kaggle_zip.exists():
        kaggle_zip.unlink()
    rows = convert(png_zip, kaggle_zip)
    with zipfile.ZipFile(kaggle_zip) as bundle:
        raw = bundle.read("submission.csv").decode()
    runs_volume.commit()
    return {"pngs": ids_written, "rows": rows, "path": str(kaggle_zip),
            "csv_head": raw.splitlines()[:2], "bytes": kaggle_zip.stat().st_size}


@app.function(
    image=kaggle_image,
    volumes={RUNS_MOUNT: runs_volume},
    timeout=300,
)
def write_readme(competition: str = DEFAULT_COMPETITION) -> dict:
    """Regenerate the README from the already-downloaded data (no re-download)."""
    from pathlib import Path

    slug = _resolve_competition(competition)
    text = _write_readme(Path(_data_dir(slug)), slug)
    runs_volume.commit()
    return {"competition": slug, "readme_chars": len(text)}


@app.function(
    image=kaggle_image,
    volumes={RUNS_MOUNT: runs_volume},
    secrets=[kaggle_secret],
    timeout=300,
)
def show_readme(path: str = README_NAME, competition: str = DEFAULT_COMPETITION) -> int:
    """Print a file from the downloaded data (default: its README)."""
    from pathlib import Path

    text = (Path(_data_dir(_resolve_competition(competition))) / path).read_text()
    print(text[:200000], flush=True)
    return len(text)


# ---- HTTP endpoint ---------------------------------------------------------

@app.function(
    image=api_image,
    volumes={RUNS_MOUNT: runs_volume},
    secrets=[kaggle_secret, token_secret],
    timeout=1800,
    max_containers=2,
)
@modal.concurrent(max_inputs=8)
@modal.asgi_app()
def api():
    import time
    from pathlib import Path

    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    TOKEN = os.environ.get("ZEROSEARCH_TOKEN", "")
    web = FastAPI(title=APP_NAME)

    @web.middleware("http")
    async def auth(request: Request, call_next):
        if request.url.path == "/":
            return await call_next(request)
        if not TOKEN or request.headers.get("x-zerosearch-token") != TOKEN:
            return JSONResponse({"error": "missing or bad X-Zerosearch-Token"}, status_code=401)
        return await call_next(request)

    @web.get("/")
    def root():
        competitions = {}
        for name, slug in COMPETITIONS.items():
            cap = int(_sget(f"daily_cap:{slug}", FALLBACK_DAILY_CAP))
            competitions[name] = {
                "competition": slug, "daily_cap": cap,
                "used_today": _used_today(slug),
                "submissions_left_today": _left_today(cap, slug),
                "data_dir": _data_dir(slug)}
        return {"ok": True, "service": APP_NAME, "competitions": competitions}

    @web.get("/files")
    def files(path: str = RUNS_MOUNT):
        """What this container sees under /runs (after a volume reload)."""
        runs_volume.reload()
        target = Path(path).resolve()
        root = Path(RUNS_MOUNT).resolve()
        if root not in target.parents and target != root:
            raise HTTPException(400, f"path must be under {RUNS_MOUNT}")
        listing = None
        if target.is_dir():
            listing = sorted(p.name for p in target.iterdir())[:200]
        return {"path": str(target), "exists": target.exists(),
                "is_file": target.is_file(),
                "size": target.stat().st_size if target.is_file() else None,
                "listing": listing}

    @web.post("/submit")
    async def submit(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "expected a JSON object")
        agent_id = str(body.get("agent_id") or "")
        raw_path = str(body.get("path") or "")
        message = str(body.get("message") or "").strip()
        if not agent_id or not raw_path or not message:
            raise HTTPException(400, "need agent_id, path and message")
        slug = _known_competition(str(body.get("competition") or DEFAULT_COMPETITION))
        if slug is None:
            raise HTTPException(400, f"unknown competition {body.get('competition')!r}")
        root = Path(RUNS_MOUNT).resolve()
        # The submission file is written by another process (a worker, the zs
        # CLI, an operator), so this container's view of the volume may be stale.
        runs_volume.reload()
        file_path = Path(raw_path).resolve()
        if root not in file_path.parents:
            raise HTTPException(400, f"path must be a file under {RUNS_MOUNT}")
        if not file_path.is_file():
            raise HTTPException(404, f"no such file: {raw_path}")
        if file_path.stat().st_size > MAX_SUBMISSION_BYTES:
            raise HTTPException(413, "submission file is too large")
        if len(message) > 500:
            raise HTTPException(400, "message is too long (Kaggle allows 500 chars)")

        kaggle = _kaggle()
        cap = _daily_cap(kaggle, slug)
        limit = _submission_limit(cap)
        if not _acquire_lock(slug):
            return JSONResponse(
                {"ok": False, "status": "busy", "public_score": None,
                 "submissions_left_today": _left_today(cap, slug),
                 "error": "another submission is in progress"}, status_code=429)
        try:
            used = _used_today(slug)
            if used >= limit:
                return JSONResponse(
                    {"ok": False, "status": "daily_cap",
                     "public_score": None,
                     "submissions_left_today": _left_today(cap, slug),
                     "error": f"daily submission cap reached ({used}/{cap} used, "
                              f"{RESERVED_SUBMISSIONS} kept in reserve)"},
                    status_code=429)
            _sset(f"subs:{slug}:{_today()}", used + 1)
            try:
                kaggle.competition_submit(str(file_path), message, slug)
            except Exception as exc:
                _sset(f"subs:{slug}:{_today()}", used)  # Kaggle did not take it
                detail = getattr(getattr(exc, "response", None), "text", "") or ""
                if "daily Submission allowance" in detail:
                    # Kaggle already spent today's allowance elsewhere: sync our counter.
                    _sset(f"subs:{slug}:{_today()}", cap)
                return JSONResponse(
                    {"ok": False, "status": "submit_failed", "public_score": None,
                     "submissions_left_today": _left_today(cap, slug),
                     "error": f"{type(exc).__name__}: {exc} {detail}"[:800]}, status_code=502)
            scored = _wait_for_score(kaggle, slug, message, file_path.name)
        finally:
            _release_lock(slug)

        public_score = scored.get("public_score")
        ok = scored.get("status") == "complete" and public_score is not None
        left = _left_today(cap, slug)
        _record(slug, {"t": time.time(), "agent_id": agent_id, "path": raw_path,
                       "message": message, "status": scored.get("status"),
                       "public_score": public_score, "left_today": left})
        _post_event({
            "kind": "kaggle_submission", "agent_id": agent_id,
            "payload": {"competition": slug, "path": raw_path, "message": message,
                        "public_score": public_score,
                        "status": scored.get("status")}})
        return {"ok": ok, "competition": slug, "public_score": public_score,
                "status": scored.get("status"), "submissions_left_today": left}

    @web.get("/submissions")
    def submissions(competition: str = DEFAULT_COMPETITION):
        slug = _known_competition(competition)
        if slug is None:
            raise HTTPException(400, f"unknown competition {competition!r}")
        history = _sget(f"history:{slug}", []) or []
        cap = int(_sget(f"daily_cap:{slug}", FALLBACK_DAILY_CAP))
        return {"competition": slug, "daily_cap": cap,
                "used_today": _used_today(slug),
                "submissions_left_today": _left_today(cap, slug),
                "submissions": history}

    return web
