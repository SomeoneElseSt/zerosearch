# Brief 8: configure the lab harness for the MeDiTwin wildfire Kaggle (backup problem)

Read `lab/CONTRACT.md` and `lab/briefs/7-siclink.md` first. All contract rules apply.

## Goal
Make a lab launch able to work on Kaggle competition `mesogeos-plus-one` ("MeDiTwin:
Extending the modalities of the MESOGEOS model": add ONE new variable to a fixed MESOGEOS
wildfire prediction model; 54 teams; #1 public score 0.91903, #2 0.91801; deadline
2027-01-23). This is a backup to SiClink: be done in ~40 minutes. Do not launch anything.

## Coordinate, do not duplicate
Another Pi agent, `mega-banana` (Murmur), is building the shared Kaggle plumbing for brief 7
right now: Modal app `zslab-kaggle` (`download()`, `POST /submit`), `lab/zs/cmd_kaggle.py`,
and the runner's `--problem` / `--kaggle-url` options. Message it first over Murmur:
agree that `download()` and `/submit` take a `competition` slug (default siclink) and that
the daily-cap counter is per competition. If it has not built a piece yet, agree who builds
it; never edit a file it is editing at the same time. The Modal secret `kaggle-api`
(env `KAGGLE_API_TOKEN`, `KAGGLE_KEY`) already works with `kaggle>=1.7.4` plus `six`.
Never print it.

## Your part
1. Read the competition: overview, rules (what "one new variable" allows, what is fixed),
   evaluation metric, data, submission format. Download the data (via the shared
   `download(competition="mesogeos-plus-one")`, into `/runs/lab-data/meditwin/` on volume
   `zerosearch-runs`) and write `/runs/lab-data/meditwin/README.md`: files, sizes, shapes,
   the fixed model, the variable slot, the submission format.
2. `lab/problems/meditwin.md`: the task, the rules, data path, metric, how to validate locally
   (a held-out split of train), that Kaggle submissions are scarce, and that GPU/CPU experiments
   go through `zs experiment run` with outputs in `out/`.
3. Reproduce the provided baseline locally and submit it once through `/submit` to get a real
   public score.

## Done
Write `lab/problems/MEDITWIN_STATUS.md` (data, baseline local + public score, daily cap,
what is left) and send DONE via Murmur to `true-bench`.
