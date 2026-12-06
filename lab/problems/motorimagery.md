# Problem: Low Cost Motor Imagery Decoding for Rehab (Kaggle, single subject)

Decode a participant's EEG into `rest` vs `move` (motor attempt) during a robotic
hand-exoskeleton task. Kaggle competition:
`low-cost-motor-imagery-decoding-for-rehab` (metric **classification accuracy**,
5 submissions/day, deadline 2027-02-19).

## Data (on the `zerosearch-runs` volume)

- Full file listing with sizes, CSV headers and row counts:
  `/runs/lab-data/motorimagery/README.md`
- `Training set/`: `S0NN-00R_eeg.csv`, 3 runs per participant, each run 50 trials
  (25 `rest`, 25 `move`), ~1,795 labelled trials in total.
- `Single subject test set/`: `S0NN_test.csv`, 40 trials per participant, 17
  participants = **680 test epochs**.
- Columns: `time`, 8 EEG channels `Fz,C3,Cz,C4,PO7,Pz,PO8,Oz` (µV, ~250 Hz), and
  `Marker_val` (empty on normal samples).
- Markers: `trial_start` (session start), `trail_start` (trial start, every 10 s),
  `move`/`rest` (cue onset in training, ~3 s after trail_start), `cue_start` (cue onset
  in the test files), `cue_stop` (~2 s after the cue), `exp_stop`.
  Recommended epoch: from the cue onset (0–8 s from trial_start is allowed; the cue
  window is 2 s).

## Task tracks (competition rule)

Each entry must be ONE track, and the pipeline may not mix methods from the other:
- **Classical DSP/ML**: e.g. FBCSP + SVM / logistic regression, band power, CSP.
- **Deep Learning**: end-to-end from raw (or minimally filtered / time-domain
  transform) EEG.
You may submit one of each as a final submission. Do not hand-tune per-participant
constants inside a DL pipeline.

## Submission format

`submission.csv` with exactly two columns `ID,TARGET`, 680 rows, `ID` 0..679 in
ascending participant order and, within a participant, epoch order in the test file
(`S001_test.csv` epochs first, then `S002`, ...). `TARGET` is `rest` or `move`.
Write strings for both columns (the competition page warns about CSV type changes).

```bash
zs kaggle submit /runs/<agent_id>/<exp_id>/out/submission.csv -m "what changed"
zs kaggle list
```

The bridge enforces Kaggle's 5/day cap, keeping 1 in reserve.

## Rules

- Score locally first (per-participant held-out split of the training runs) and
  **submit only if the calibrated local score beats the public #1 (0.93)**, i.e.
  local gain over the 0.64-public baseline >= 0.29 after measuring the offset.
  Submissions are limited to 5/day.
- GPU experiments go through `zs experiment run`:
  `zs experiment run --exp-id <agent_id>-<what> --problem motorimagery --gpu L4`
  (no `--tiles`). Write the submission CSV to `$WORK_DIR/out/`.
- Baseline to beat (calibration): per-participant band power (theta/mu/beta) +
  logistic regression, 680 rows, **public score 0.64** (live on Kaggle; public #1
  is 0.93), at
  `/runs/lab-data/motorimagery/calibration/submission.csv`.
- **Public/local calibration (mandatory before any submission).** Local CV
  accuracy is optimistic compared with the public test, so a candidate must not
  be judged on local accuracy alone. Measure the offset by scoring the SAME
  bandpower + logistic-regression baseline on your per-participant CV split:
  `offset = local_accuracy(baseline) - 0.64`. Then a candidate is submittable
  only if `local_accuracy(candidate) >= 0.93 + offset` (equivalently: its local
  gain over the baseline must be at least `0.93 - 0.64 = 0.29`). Record the
  measured offset and both local scores in your finding; if the offset makes the
  bar unreachable, say so explicitly with the numbers instead of submitting.
- Check what others already did first: `zs finding list`, `zs task list`; post every
  finding with `zs finding post`.
