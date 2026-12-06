# 7-kaggle: SiClink Kaggle bridge

Owner: `lab/kaggle/`, `lab/zs/cmd_kaggle.py`, `lab/problems/siclink.md`. Deployed app:
`zslab-kaggle` (https://stiven-martinez--zslab-kaggle-api.us-east.modal.run).

## What works

### `lab/kaggle/app.py` (`zslab-kaggle`, deployed)
- `download()`: pulls every competition file into `/runs/lab-data/siclink/` on the
  `zerosearch-runs` volume, unzips it (kaggle 2.x leaves the archive compressed) and writes
  `/runs/lab-data/siclink/README.md` with every file's size, npz keys with shapes/dtypes,
  csv headers/rows and the sample-submission format. Ran once: 88 files, 238 MiB.
  The official dataset is `siclink_chinese_character_decoding_dataset/` (catalog.json,
  train/test npz per mouse+session, `train/pictures.npz`).
- `write_readme()`: regenerates the README from the volume without re-downloading.
- `show_readme(path)`: prints any downloaded file (used to inspect catalog/README/adapter).
- `baseline()`: per-mouse ridge regression from 25 ms spike-count bins to pixels
  (mice1 1340 features, mice2 780, 43,968 train trials each), predicts all 30,200 test
  samples, packs the official PNG zip and runs the official adapter
  (`convert_to_kaggle.py`) to produce
  `/runs/lab-data/siclink/baseline/kaggle_submission.zip` (49 MB, 30,200 rows).
- ASGI endpoint, auth `X-Zerosearch-Token` (secret `zerosearch-token`):
  - `POST /submit {agent_id, path, message}`: path must be a file under `/runs`; enforces
    Kaggle's real `maxDailySubmissions` (read from the competition metadata, cached in
    `modal.Dict zslab-kaggle-state`) with a lease lock and a per-day counter, submits,
    polls until scored, records history, posts a `kaggle_submission` event to the hub
    `POST /events`, returns `{ok, public_score, status, submissions_left_today}`.
  - `GET /submissions`: our submissions with scores, cap and remaining count.
  - `GET /`: service info and cap counters.
  - The daily counter is rolled back when Kaggle rejects a submission, and is synced to
    the cap when Kaggle says the allowance was already used elsewhere.
- `lab/zs/cmd_kaggle.py`: `zs kaggle submit <file> -m "<msg>"` and `zs kaggle list`
  (config key `kaggle_url`, added to `zslib.KAGGLE`).

### Runner (`lab/runner/`)
- Config `problem` (default: `PROBLEM.md`): when set, `{problem}` in the persona is
  `lab/problems/<problem>.md` and each agent's `/opt/zslab/config.json` gets
  `"problem"` and `"kaggle_url"`. Existing behaviour is unchanged when unset.
- `launch.py start --problem siclink --kaggle-url <url>` passes both.
- `lab/problems/` is shipped to `/opt/zslab/problems/` in the runner image.

### Gateway (`lab/gateway/`, redeployed)
- `zs experiment run --tiles` is optional; `--problem <name>` (default from the agent
  config) marks a non-city experiment: the gateway skips hidden/known-tile checks and
  runs `run.py` without `--tiles` (same for `--preflight` with no tile). City behaviour
  (tile checks, `--tiles` passed to `run.py`) is unchanged when `problem` is empty.

### Persona (`lab/agent/persona.md`)
City-only lines (worker docs, tiles, `/data`, splat/cameras contract, coverage, scale
test) are now labelled city-only; added `zs kaggle` and `--problem` lines. The loop is
unchanged.

### `lab/problems/siclink.md`
Task, data paths + README, metric (OCF, mean of the three task means), submission format
(PNG zip -> adapter -> `kaggle_submission.csv` inside a zip), and the rules: score
locally on a held-out split first, submit only what beats the local best, GPU work via
`zs experiment run`, predictions to `out/`.

## How it was tested
- `download()` ran in Modal and the README was read back from the volume
  (`modal volume get`), including real npz shapes (e.g. `spike_samples` int32,
  `group_ptr` int64) and the sample submission (`sample_id,prediction` base64 PNG).
- Kaggle auth verified inside Modal with the `kaggle-api` secret (token never printed;
  kaggle 2.2.5 uses `KAGGLE_API_TOKEN`; `six` must be installed explicitly).
- `baseline()` ran and the adapter validated all 30,200 ids and PNG formats.
- `POST /submit` was exercised through the deployed endpoint (a throwaway Modal function
  holding `zerosearch-token`) with the baseline zip and then the raw csv. Both were
  rejected by Kaggle with **400 "Your team has used its daily Submission allowance (1)
  today"**; our counter rolled back correctly (nothing was spent by us) and
  `GET /submissions` returned the cap state. **No public score yet.**
- Gateway no-tile path: a throwaway entrypoint ran `run_experiment(cpu_preflight=True,
  tiles=[], problem="siclink")` -> `status: ok`, `out/result.json` written, run.py invoked
  without `--tiles`. `zslab-gateway` was redeployed after that test (the city launch was
  never stopped).

## Daily cap
**1 submission per day** (`maxDailySubmissions: 1`, read from the Kaggle API), resetting
at 00:00 UTC. One is kept in reserve when the cap allows it; with a cap of 1 the single
submission is spendable and the counter blocks a second.

## Baseline
Ridge on 25 ms binned spike counts, per mouse, 4096 pixel outputs. Artifacts:
`/runs/lab-data/siclink/baseline/{submission.zip,kaggle_submission.zip,submission.csv}`.
Public score: **not obtained** (daily allowance already used outside this tooling).

## What is left
- Spend tomorrow's submission on the baseline (or a better candidate) via
  `zs kaggle submit ... -m ...` and record the public score here.
- A full no-tile GPU experiment through the deployed gateway (only the CPU preflight was
  tested; the loop gate needs a registered hub agent with this cycle's loop steps).
- `launch.py start --problem siclink ...` is the reviewer's call, not run here.
- `lab/kaggle/app.py` is shared with brief 8 (MeDiTwin): multi-competition support was
  added by complete-petunia on top of this work.
