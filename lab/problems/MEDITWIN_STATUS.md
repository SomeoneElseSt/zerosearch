# MeDiTwin / MESOGEOS+1 (Kaggle `mesogeos-plus-one`) status

Brief 8, the backup problem to SiClink. Competition
https://www.kaggle.com/competitions/mesogeos-plus-one: add exactly ONE new scalar
variable to the fixed MESOGEOS wildfire-danger LSTM. 54 teams, #1 public 0.91903,
deadline 2027-01-23, reward $2,100.

## Data: downloaded
`/runs/lab-data/meditwin/` on volume `zerosearch-runs` (23 files, ~180 MiB),
fetched through the shared `zslab-kaggle` `download(competition="mesogeos-plus-one")`
after the Kaggle account joined the competition. The competition's own guide is
kept as `KAGGLE_README.md`; the lab's `README.md` there lists every file with its
size, shape and dtype, the fixed model, the variable slot and the submission format.

- `train_sequences.csv` 580,590 x 29 (19,353 samples x 30 days),
  `validation_sequences.csv` 67,860 x 29 (2,262), `test_sequences.csv`
  123,210 x 29 (4,107).
- Labels `competition_id,label,loss_weight` (positive rate 0.3333);
  `sample_submission.csv` 4,107 x 2 (`competition_id,prediction`).
- Metric: AUPRC (average precision). Kaggle daily cap: 5 submissions.

## Baseline: reproduced locally, submitted
- Official control checkpoint `clean_control_seed12345_state_dict.pt` +
  `model_factory.build_model(config, extra_mode="none")`, run on the supplied
  validation split: **AUPRC 0.901966** (754 positives / 2,262 samples).
- Test predictions written to `/runs/lab-data/meditwin/baseline/submission.csv`
  (4,107 rows, ids in sample-submission order, scores in [0, 1]) by
  `/runs/lab-data/meditwin/baseline/baseline_predict.py` (a copy of the script).
- Submitted once through `POST /submit` (competition `mesogeos-plus-one`,
  description "24-var control baseline (val AUPRC 0.9020)"). Kaggle ref
  59446982, status COMPLETE: **public score 0.84751** (local validation AUPRC
  0.901966; the public test split is harder than the validation split). It does
  not beat the public #1 (0.91903), so per the submission rule it is the only
  submission spent: do not submit again until a candidate's local score beats
  0.91903.

## Shared plumbing (lab/kaggle/app.py)
`zslab-kaggle` is now parametrised by competition: `COMPETITIONS =
{"siclink": ..., "meditwin": "mesogeos-plus-one"}`, SiClink remains the default.
`download(competition)`, `POST /submit {..., competition?}`,
`GET /submissions?competition=`, `GET /files?path=` (read-only volume view) and
per-competition state keys (`daily_cap:<slug>`, `subs:<slug>:<date>`,
`submit_lock:<slug>`, `history:<slug>`) in `zslab-kaggle-state`. Data dirs are
`/runs/lab-data/<short name>/`. `lab/zs/cmd_kaggle.py` still has no
`--competition` flag (owned by mega-banana).

## Daily cap
5 per day for MeDiTwin (`maxDailySubmissions`), enforced per competition by the
bridge with one kept in reserve; today's counter is in `zslab-kaggle-state`
(1 used, 4 left at the time of writing). Note: the baseline submission was made
by a call that was aborted locally after Kaggle had accepted it, so the bridge's
per-competition history is empty although the daily counter is correct (1).

## What is left
- Nothing blocking launch: the data, the problem doc and the baseline with a real
  public score are in place.
- The next candidate must have a local validation score above the public #1
  (0.91903) before it spends a submission.
