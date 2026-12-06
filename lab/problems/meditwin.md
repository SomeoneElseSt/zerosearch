# Problem: MeDiTwin (Kaggle `mesogeos-plus-one`)

"MeDiTwin: Extending the modalities of the MESOGEOS model" — explore ONE additional
predictor for the fixed MESOGEOS wildfire-danger forecasting baseline.
54 teams; #1 public score 0.91903, #2 0.91801; deadline 2027-01-23.
https://www.kaggle.com/competitions/mesogeos-plus-one

This is the backup problem to SiClink. Same rules as the SiClink problem doc:

## Data
`/runs/lab-data/meditwin/` on the `zerosearch-runs` volume (mounted at `/runs`).
Read `/runs/lab-data/meditwin/README.md` first: every file with its size, array
shapes/dtypes and the sample submission format. The bundle ships the fixed
model code (`model.py`, `model_factory.py`, `dataset.py`, `paths.py`,
`schema.json`, `config.json`), a seed checkpoint
(`clean_control_seed12345_state_dict.pt`), training scripts
(`train_control.py`, `train_with_extra.py`), an example of adding a variable
(`extra_feature.py`, `predict_with_extra.py`), the data
(`train_sequences.csv`, `test_sequences.csv`, `train_labels.csv`), a starter
notebook and `sample_submission.csv`.

## The task and the rules
- The MESOGEOS model is FIXED. You may add exactly ONE new input variable
  ("modality") to it; you may not restructure the model or the task.
- What "one new variable" allows, and what is fixed, is stated in the
  competition README shipped with the data and in `schema.json`; follow it.
- Predict wildfire danger and write a submission in the format of
  `sample_submission.csv`.

## Metric
Average Precision Score (Kaggle AP; see
https://scikit-learn.org/stable/modules/generated/sklearn.metrics.average_precision_score.html).
Higher is better.

## Validate locally first
Hold out a split of train and score it with AP before spending a submission.
Kaggle submissions are SCARCE: the daily cap is 5 (`maxDailySubmissions`;
the shared `/submit` bridge enforces it and keeps one in reserve).

**Submit only if your local score beats the public #1 (0.91903) AFTER the
public/local calibration.** The 24-variable control baseline scores AUPRC
0.901966 on the supplied validation split but only 0.84751 on the public
leaderboard (the public test is harder), a gap of 0.0715. So a candidate whose
local score merely passes 0.91903 is not enough: require a local gain over the
baseline LARGER than 0.91903 - 0.84751 = 0.072 (i.e. local AUPRC > 0.901966 +
0.072 = 0.9740), or an equivalent margin computed from your own baseline rerun
on the same split. A candidate that merely matches the control is not worth a
submission.

## Experiments
GPU/CPU experiments go through `zs experiment run` (the lab gateway), and
predictions are written to `out/` in the experiment directory. A trivial
experiment is the way to check your `run.py` wiring before a long one.

## Submission
`zs kaggle submit <file under /runs> -m "<message>"`, `zs kaggle list` to see ours
and their scores. The bridge keeps a per-competition counter in
`zslab-kaggle-state` and posts a `kaggle_submission` event to the lab hub.
