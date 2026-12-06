# Brief 7: point the lab harness at the SiClink Kaggle competition

Read `lab/CONTRACT.md` first. All its rules apply (never touch `zerosearch-*` apps, never
read or print secrets, no mocks, no commits, uv for Python).

## Goal
A second lab launch must be able to work on the Kaggle competition
`siclink-mouse-visual-reconstruction-bci-challenge` (reconstruct 64x64 grayscale images
from mouse visual-cortex spikes; metric OCF 0-100; deadline Jan 2027). The city launch
`lab-6ac991` is running right now on the same hub/gateway/runner: do not break it.
Time matters: aim to be done in ~45 minutes.

## What exists
- Modal secret `kaggle-api` with env `KAGGLE_API_TOKEN` and `KAGGLE_KEY` (same value, a
  Kaggle API token; there is no username). Never print it. Test auth only inside Modal
  (e.g. `kaggle competitions files -c <slug>` with a recent `kaggle` package; the token
  format may need `KAGGLE_API_TOKEN`).
- The user has (or will have) accepted the competition rules on kaggle.com.
- Volume `zerosearch-runs` is mounted at `/runs` in agent sandboxes and GPU workers.

## Build
1. `lab/kaggle/app.py`, Modal app `zslab-kaggle`:
   - function `download()`: download + unzip the competition data into
     `/runs/lab-data/siclink/` on volume `zerosearch-runs`; write
     `/runs/lab-data/siclink/README.md` listing every file with sizes, array shapes/dtypes
     and the sample submission format. Run it once.
   - ASGI endpoint, auth header `X-Zerosearch-Token` (secret `zerosearch-token`):
     `POST /submit {agent_id, path, message}` (path is a file under `/runs`): submit to
     Kaggle, poll until scored, return `{ok, public_score, status, submissions_left_today}`.
     Enforce Kaggle's daily submission cap (find the real number; keep a counter in
     `modal.Dict zslab-kaggle-state`; always keep 1 in reserve). Post an event
     `{kind: "kaggle_submission", agent_id, payload: {path, message, public_score}}` to the
     lab hub `POST /events`. `GET /submissions` lists ours with scores.
2. `lab/zs/cmd_kaggle.py`: `zs kaggle submit <file> -m "<msg>"` and `zs kaggle list`.
   Config key `kaggle_url` in `/opt/zslab/config.json`.
3. Runner (`lab/runner/`): config `problem` (default: current PROBLEM.md). If set, the
   persona's `{problem}` is `lab/problems/<problem>.md` (ship `lab/problems/` in the image),
   and `kaggle_url` goes into each agent's config. `launch.py start --problem siclink
   --kaggle-url <url>` passes both. Keep existing behaviour when unset.
4. `lab/problems/siclink.md`: the task, data path and README, the metric, the submission
   format, and the rules: Kaggle submissions are scarce (score locally on a held-out split of
   train first; submit only a candidate that beats your local best), GPU experiments go through
   `zs experiment run` like the city problem, write predictions to `out/` in the exp dir.
5. Gateway (`lab/gateway/`): `zs experiment run` currently requires `--tiles` and the CPU
   preflight requires a known city dev tile. Make experiments work for a non-city problem
   (e.g. `--tiles` optional / a `--problem siclink` that skips tile checks and city output
   checks) without changing city behaviour. Redeploy `zslab-gateway` only after testing with a
   throwaway app name; experiments of `lab-6ac991` may be running, so deploy between them is ok
   (Modal finishes in-flight calls) but never stop the app.
6. Persona (`lab/agent/persona.md`): make city-only lines (worker docs, tiles, Mapillary)
   say they apply to the city problem only. Do not change the loop.

## Test
- `download()` ran; README lists real shapes.
- A tiny real baseline (e.g. ridge regression from spike counts to pixels, or the sample
  submission) submitted through `POST /submit` returns a real public score.
- `zs experiment run` of a trivial siclink run.py works through the deployed gateway.
- `launch.py start --problem siclink ...` is NOT run by you; the reviewer launches.

## Done
Write `lab/kaggle/STATUS.md` (what works, how tested, baseline score, daily cap, what is
left) and send DONE via Murmur to `true-bench`.
