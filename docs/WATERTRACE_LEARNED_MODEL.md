# Learned detector: protocol and model card

`surface-water-unet-v2` is a compact U-Net that reads the same calibrated VV/VH
radar as the v1 threshold screen and returns the same three states: water, no
water, unknown. It runs through OpenCV DNN, so the application gains no new
runtime dependency.

**Status: experimental option, not the default.** It is much better than v1 on ten
known flood events and slightly worse on the one unseen event, so it did not meet
the promotion rule below.

## Protocol

Recorded 24 December 2026, before any model was trained and before any learned
model was scored on the test or Bolivia splits. This is a repository protocol,
not external preregistration.

**Data roles (Sen1Floods11 v1.1, hand labels)**

| Split | Chips | Role |
|---|---:|---|
| train | 252 | Fit weights and input normalization |
| valid | 89 | Pick the checkpoint, probability calibration and abstention band |
| test | 90 | Scored once, after everything above is frozen. Shares its 10 events with train; already exposed to the project through v1 |
| bolivia | 15 | Scored once, at the same time. A flood event absent from every other split and never used by this project before |

**Model selection.** Score = mean of pooled water IoU and the unweighted mean of
per-event water IoU, on valid. Ties go to the smaller model.

**Abstention.** Calibrate the logit with two parameters (scale and offset) on
valid. Pixels with calibrated water probability inside `0.5 ± d` are unknown.
Choose the largest `d` in {0, .05, …, .45} that costs at most 1 point of pooled
valid IoU, counting unknown water as missed, and that still assesses at least 90%
of labeled valid pixels. As in v1, pixels touching invalid input and isolated
water components under 9 pixels are unknown.

**Out-of-range input.** Pixels whose 3×3 median VV, VH or VV−VH falls outside the
0.01–99.99% range of the training pixels are unknown: the network has no evidence
about how it behaves there.

**Scoring** is identical to the [v1 benchmark](WATERTRACE_BENCHMARK.md): unknown
counts as missed water, rejected chips stay in the denominator, every event is
reported.

**Promotion rule.** v2 becomes the default only if it beats v1 on pooled IoU on
both test and Bolivia, and the 95% event-clustered bootstrap interval for the
paired test IoU difference excludes zero. Otherwise v1 stays the default and the
result is published anyway. v1 remains selectable in either case.

## Selection (validation only)

| Candidate | Parameters | Selection score | Pooled IoU | Event-mean IoU |
|---|---:|---:|---:|---:|
| **Width 16** (chosen, step 1,800) | 1,226,305 | **0.6204** | 0.6415 | 0.5993 |
| Width 8 (step 2,400) | 307,297 | 0.6182 | 0.6400 | 0.5964 |

The margin is negligible; the wider model was kept because the rule was fixed in
advance. The protocol gave an abstention band of ±0.10 for it, at which validation
pooled IoU is 0.624 with 98.1% of pixels assessed. v1 scores 0.464 with 65.8%.

Both candidates used seed 0. An earlier full run was stopped at step 400 because
weight averaging started from untrained weights; it was fixed before any
candidate was compared.

## Results

Scored once on 24 December 2026 with weights `607621bcab66…`.
[Test counts](benchmarks/watertrace-v2-test.json) ·
[Bolivia counts](benchmarks/watertrace-v2-bolivia.json).

| Split | Detector | Precision | Recall | IoU | Assessed |
|---|---|---:|---:|---:|---:|
| Test, 10 known events | v1 | 75.6% | 52.9% | 45.1% | 68.6% |
| | **v2** | 86.3% | 73.0% | **65.4%** | 97.9% |
| Bolivia, unseen event | **v1** | 89.9% | 63.1% | **58.9%** | 79.0% |
| | v2 | 89.6% | 61.0% | 57.0% | 96.2% |

The paired test gain is 20.3 IoU points (95% event-clustered interval 8.9 to 37.4).

**Decision: v1 stays the default.** The rule required a win on both splits.

### v2 is confidently wrong about water more often

Share of labeled water that each detector missed, split by how it missed it:

| Split | Detector | Missed as unknown | Missed as "no water" |
|---|---|---:|---:|
| Test | v1 | 34.7% | 12.5% |
| | v2 | 6.2% | 20.8% |
| Bolivia | v1 | 32.1% | 4.8% |
| | v2 | 7.1% | 31.9% |

v1 mostly misses water by declining to answer; v2 mostly misses it by calling it
dry. On Bolivia that is 145,241 pixels against 21,628. For a tool whose purpose is
to keep missing evidence from looking safe, this matters more than the IoU gap,
and it is why reports from v2 carry an explicit warning.

### Every test event

| Event | v1 IoU | v2 IoU | v2 precision | v2 recall |
|---|---:|---:|---:|---:|
| Ghana | 40.9% | 48.5% | 88.2% | 51.9% |
| India | 66.4% | 67.7% | 86.2% | 76.0% |
| Mekong | 68.0% | 85.0% | 92.7% | 91.1% |
| Nigeria | 62.3% | 87.4% | 92.6% | 93.9% |
| Pakistan | 16.2% | 18.7% | 64.1% | 20.9% |
| Paraguay | 34.4% | 54.5% | 80.5% | 62.7% |
| Somalia | 24.3% | 39.7% | 85.9% | 42.5% |
| Spain | 56.2% | 72.2% | 84.4% | 83.4% |
| Sri Lanka | 20.8% | 87.0% | 95.2% | 91.0% |
| USA | 40.2% | 55.4% | 68.8% | 74.0% |

Pakistan is still a failure for both detectors, and v2 recall there is lower than
v1's 24.1%.

### The test split flatters trained models

No chips overlap between splits, but 44 of the 90 test chips touch a train or
valid chip (35 touch a train chip). Gains shrink away from them:

| Test chips | v1 IoU | v2 IoU |
|---|---:|---:|
| Touching a train/valid chip (44) | 48.8% | 71.9% |
| Isolated (46) | 40.2% | 55.2% |

## Limits

- One unseen event of 15 chips cannot establish how v2 behaves on unseen floods in
  general, in either direction. It does rule out assuming the test gain transfers.
- Bolivia is now exposed. Another candidate needs a new unseen event for a blind
  claim.
- Labels mark water, not new flooding, crop damage, depth or access safety.

A reasonable next step is to select models by leave-one-event-out validation and
penalize confident misses, instead of selecting on chips from known events.

## Weights

The trained weights are not in this repository. They derive from
[Sen1Floods11](https://github.com/cloudtostreet/Sen1Floods11) labels, whose terms
are unconfirmed, as with the [imagery itself](WATERTRACE_DATA.md). Confirm those
terms before sharing weights.

Without them the app uses the threshold screen, and choosing v2 gives an error, never
a silent substitute. To use v2, train it with the commands below, then copy
`surface-water-unet-v2.onnx` and its `.json` from the output folder into
`watertrace/models/`. Keep the pair together: weights load only if their SHA-256
matches the `.json`.

## Reproduce

```sh
# Score the installed weights (runtime environment only; without weights, v1 alone)
.venv/bin/python scripts/fetch_watertrace_data.py --split test
.venv/bin/python scripts/fetch_watertrace_data.py --split bolivia
make reproduce OUT=artifacts/v2-reproduction
make blind

# Retrain (about 10 minutes on an Apple M3; use a separate environment)
python3 -m venv .venv-train
.venv-train/bin/python -m pip install -r requirements-train.txt
.venv/bin/python scripts/fetch_watertrace_data.py --split train
.venv/bin/python scripts/fetch_watertrace_data.py --split valid
.venv-train/bin/python scripts/train_watertrace_model.py --output artifacts/v2-training
```

Retraining on a GPU is not bit-for-bit deterministic, so expect close scores and a
different digest, and scores that do not exactly match this page.
