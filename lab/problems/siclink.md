# Problem: SiClink mouse visual-cortex reconstruction (Kaggle)

Reconstruct the 64x64 grayscale Chinese character a mouse saw from its visual-cortex
spike activity. Kaggle competition:
`siclink-mouse-visual-reconstruction-bci-challenge` (deadline 2027-01-20, metric OCF 0-100,
higher is better).

## Data (on the `zerosearch-runs` volume, read-only in spirit)

- Full file listing with sizes, array shapes/dtypes and the sample submission:
  `/runs/lab-data/siclink/README.md`
- Official dataset (the one to use): `/runs/lab-data/siclink/siclink_chinese_character_decoding_dataset/`
  - `catalog.json` indexes every `train/` and `test/` block: `{split, task, mouse, session,
    path, n_units, n_samples}`, plus `window_ms=250`, `sample_rate_hz=30000`, `image_size [64,64]`.
  - `train/pictures.npz`: `images` uint8 `(2748, 64, 64)`.
  - `train/<mouse>/session<N>.npz` and `test/task<1|2|3>/<mouse>/session<N>.npz`: per-session
    spike events. Arrays: `sample_ids` (str), `group_ptr` (sample -> trial range),
    `trial_ptr` (trial -> spike range), `spike_samples` (int32, sample offsets in the 250 ms
    window), `unit_index` (int32), and `target` (train only: index into `pictures.npz`).
- Official participant package + example code:
  `/runs/lab-data/siclink/participant_package_en/participant_package_en/`
  (`src/dataloader.py` gives per-trial binary spike matrices, `src/ocf/` scores OCF locally,
  `example/` is a DDPM baseline).
- Submission adapter: `/runs/lab-data/siclink/kaggle_submission_adapter/kaggle_submission_adapter/`
  (`convert_to_kaggle.py`, `sample_submission.csv`).

## Tasks

- task1: unseen characters in the same session (20 repeats per test sample).
- task2: seen characters on a new day (extra session 5, 4 repeats).
- task3: seen characters, a single held-out trial.
30,200 test samples total (task1 2,720, task2 5,496, task3 21,984).

## Metric

OCF (0-100): contour/directional-energy agreement between the generated and reference image
after constrained registration. The final score is the equal mean of the three task means:
`(S1 + S2 + S3) / 3`. The reference is binarized at 128; the submission is grayscale in [0,1].
Score locally with `src/ocf/score.py` on a held-out split of `train/`.

## Submission format

Kaggle wants `kaggle_submission.zip` containing one `submission.csv` with exactly
`sample_id,prediction` (30,200 rows), where `prediction` is the base64 of a 64x64 8-bit
single-channel PNG. Build it with the adapter:

```bash
# submission.zip = task1/test_task1_pic0.png ... task3/test_task3_pic21983.png
python convert_to_kaggle.py submission.zip kaggle_submission.zip
```

Then spend a submission through the bridge (do NOT upload to Kaggle directly):

```bash
zs kaggle submit /runs/<agent_id>/<exp_id>/out/kaggle_submission.zip -m "what changed"
zs kaggle list
```

The bridge enforces Kaggle's daily cap (SiClink allows **1 submission per day**, and 1 is
kept in reserve) and returns the public score.

## Rules

- **Submissions are scarce (1/day).** Score locally on a held-out split of `train/` first.
  Submit only a candidate that beats your local best. Never spend a submission on a format
  test - validate IDs and PNG format with the adapter locally.
- GPU experiments go through `zs experiment run` like the city problem:
  `zs experiment run --exp-id <agent_id>-<what> --problem siclink --gpu L4` (no `--tiles`;
  this problem has no city tiles). Write predictions, the PNG zip and
  `kaggle_submission.zip` to `$WORK_DIR/out/`.
- Write `out/summary.md` (what you tried, what you measured, why it might matter) and
  `out/method.md` for every candidate.
- Data is small enough for CPU work; use the GPU for model training, not for reading npz.
- Check what others already did first: `zs finding list`, `zs task list`.
- Post every finding, good or bad: `zs finding post --title .. --summary ..`.
