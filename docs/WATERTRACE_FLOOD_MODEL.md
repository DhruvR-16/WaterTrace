# Flood model v3: protocol and model card

`flood-unet-v3` is a U-Net trained on this project's own dataset of floods in farming
districts of India and Bangladesh. It reads radar images of a place and marks open
water at 20 m. It is compared with the operational Copernicus Global Flood Monitoring
(GFM) map of the *same satellite pass*.

## Protocol

Recorded 29 December 2026, before any score on a test square was seen. This is a
repository protocol, not external preregistration.

**Data.** Squares of 10 × 10 km around 15 districts of India and 6 of Bangladesh,
June 15 to October 31, 2021 to 2026, built by `scripts/build_flood_dataset.py`:

- *Input:* Sentinel-1 VV and VH, terrain-corrected. The monsoon image, and the last
  March–May image from the same satellite track.
- *Labels:* made by a fixed rule from a Sentinel-2 photo taken within 24 hours of the
  monsoon image. No person drew them. Open water: MNDWI > 0.1 and NDWI > 0. Not water:
  both below 0. Everything between is "wet or mixed" and is not used for training.
  Clouds, their shadows and a 160 m edge around them are left out. So is ground that
  looks like "not water" but is dark in short-wave infrared (below 0.10), which can be
  water hidden by algae.
- *Choice of squares:* per district and year, from the four photos with the most extra
  water and two random ones: up to two or three squares with at least 1% unusual water,
  and one other. No radar image, flood map or model takes part in the choice. Floods are
  therefore over-represented on purpose.

| Split | Places | Years | Role |
|---|---|---|---|
| train | 18 districts | 2021–2024 | Fit weights and input scaling |
| valid | Same districts | 2025 | Pick the model, the checkpoint and the water threshold |
| test-2026 | Same districts, 0.25° blocks never used for training in any year | 2026 | Scored once: new place and new year |
| test-unseen | Bhadrak and Kendrapara (Odisha, India) and Sunamganj (Bangladesh), never used for training | 2021–2026 | Scored once: new districts |

**Candidates.** Five, with the same steps, seed and settings: a U-Net trained from
scratch at width 16 and 32, each with and without the dry-season image, and one with the
dry-season image whose MobileNetV2 encoder starts from ImageNet weights.

**Choice.** On valid, outside usual rivers and ponds, take the threshold at which 97% of
marked pixels are right, then the candidate that finds the most open water there. Ties
within one point go to the smaller model.

**Scoring.** On 20 m pixels, only outside the rivers and ponds Copernicus lists as
usual water, because new water is what matters for a field.

- *Found:* share of open water in the photo that was marked as water. Land that
  Copernicus could not assess counts as not found, since the user gets no answer there.
  The same comparison without that land is reported beside it.
- *Right:* share of marked pixels that are open water or wet and mixed ground in the
  photo.
- Copernicus gets the union of its flood and water layers.
- For context, not part of the rule: a single brightness threshold on the monsoon VV
  image, chosen on valid in the same way as the model's threshold.

**Rule for the app.** v3 is used in the field check only if, on **both** test splits:

1. it finds at least 10 points more open water than Copernicus,
2. the 95% interval of that gain, resampling whole photo dates, stays above zero, and
3. at least 95% of what it marks is right.

Otherwise it stays an experiment and the result is published anyway.

### What changed on the way, before any test score

- A first dataset of 93 squares used seven large Indian regions. Its validation scores
  showed that the photo rule called algae-green fish ponds in coastal Andhra "not
  water". The infrared check above fixes that at its source, and Andhra is no longer used.
- That dataset's test squares held little unusual water apart from two floods. It was
  replaced by the present one, with more places, a second country and squares chosen
  towards floods. None of its test squares was ever scored.
- The present dataset was planned from 2019. Collection stopped at its 10 GB limit after
  2021, newest year first. It has 307 squares: 174 train, 49 valid, 41 test-2026 and 43
  test-unseen. One valid square was left out because its Copernicus layer is missing.
- The pretrained candidate was added with the present dataset.
- Averaging eight turned views of each image was tried on the first validation set. It
  gained 0.2 points and was dropped.

## Results

Scored on 29 December 2026 with `scripts/evaluate_flood_model.py`, through the app's own
OpenCV code. Before the run, the script reproduced the validation score of the training
run on another machine (80.76% found, 97.06% right), and no test square overlapped a
training or validation square.

**The rule was met on both test splits.**

| | test-2026: 41 squares, 10,458 ha | test-unseen: 43 squares, 13,317 ha |
|---|---:|---:|
| Found by v3 | **80.2%** | **46.9%** |
| Found by Copernicus | 31.8% | 15.6% |
| Found by the single threshold | 58.6% | 22.6% |
| Gain of v3 over Copernicus | +48.4 points | +31.3 points |
| 95% interval of the gain | +26.8 to +60.3 | +18.7 to +44.2 |
| Right, v3 | 96.7% | 95.6% |
| Right, Copernicus | 97.9% | 97.3% |

### Where the gain comes from

Copernicus deliberately gives no answer for some land. On test-2026 that land holds 57% of
the open water, on test-unseen 19%. On the land that **both** maps judged:

| Found, shared land only | v3 | Copernicus | 95% interval of the difference |
|---|---:|---:|---:|
| test-2026: 4,457 ha | 74.0% | 74.6% | −9.8 to +6.5 points |
| test-unseen: 10,776 ha | **47.3%** | 19.2% | +13.1 to +43.0 points |

So on test-2026 v3 is not better at seeing water than Copernicus. It answers in more
places, and it is right there. In the unseen districts it also finds more on the same land.
v3 is slightly less often right than Copernicus on both splits.

The first version of the scoring script left the unjudged land out for Copernicus only.
This table was added right after the test, with the same weights and threshold. The
numbers of the rule did not change.

### By district

| Test-2026 | Open water, ha | Found, v3 | Found, Copernicus | Right, v3 |
|---|---:|---:|---:|---:|
| Sirajganj | 3,273 | 90% | 31% | 99% |
| Morigaon | 1,612 | 68% | 12% | 93% |
| Malda | 1,262 | 88% | 14% | 95% |
| Barpeta | 924 | 75% | 50% | 99% |
| Bahraich | 801 | 57% | 58% | 99% |
| Rajshahi | 801 | 87% | 18% | 97% |
| Gorakhpur | 793 | 93% | 84% | 92% |
| Ballia | 389 | 91% | 13% | 100% |
| Kapurthala | 360 | 65% | 37% | 98% |
| Faridpur | 166 | 36% | 3% | 96% |
| Dhemaji | 56 | 5% | 1% | 100% |
| Gurdaspur | 16 | 37% | 20% | 48% |
| Chandpur | 6 | 13% | 2% | 88% |

| Test-unseen | Open water, ha | Found, v3 | Found, Copernicus | Right, v3 |
|---|---:|---:|---:|---:|
| Sunamganj | 9,027 | 60% | 22% | 96% |
| Kendrapara | 2,819 | 26% | 4% | 94% |
| Bhadrak | 1,472 | 9% | 1% | 95% |

## Model card

- **Chosen model:** U-Net with a MobileNetV2 encoder that starts from ImageNet weights,
  6,629,809 parameters, reading the monsoon and the dry-season image. Step 3,600 of 4,000.
- **Validation, water found at 97% right:** 80.8% for the chosen model. From scratch with two
  images: 79.2% (width 32) and 78.9% (width 16). Monsoon image only: 78.1% and 78.3%.
- **Trained** on one Tesla T4 on Kaggle in about 95 minutes for all five candidates, with
  `notebooks/1-flood-dataset.ipynb` and `notebooks/2-flood-training.ipynb`.
- **Runs** in OpenCV DNN on a laptop processor, about 0.07 s per 10 × 10 km square on an M3.
- **Status:** in the field check since 30 December 2026, next to Copernicus. See below.

### In the field check

- For each Copernicus pass, the app downloads the radar image of the same pass, and the last
  March to May image of the same track that was taken before the checked dates.
- A pixel counts as flooded if Copernicus or the model marks it. Usual rivers and ponds are
  left out, as in the test. The page shows what only the model marked in its own colour.
- The model can add a field to the visit list. It can never call a field dry or remove a field.
- If the radar cannot be downloaded, the check continues with Copernicus alone and says so.
- On five test squares, the app's download and answer matched the published test pixel for pixel.

**False alarms in the dry months.** Checked on 30 December 2026: the 415 Indian fields of the
earlier field test, 15 February to 10 April 2026, 3,778 looks at a field. Squares of the right
size at each field's location stood in for its outline.

- Only the model marked water on 5 fields, on 8 looks. Satellite photos from the same days show
  that one was really wet (Andhra). The other 4 were wrong: three with bare dry soil in Odisha
  and one with a dense green crop in Bihar.
- Copernicus marked 3 fields, all in Assam, on 27 looks. Photos show water on two of them.
- Outside June to October the model is therefore less certain, and the page says so.

### Limits

- In new districts it misses about half of the open water, and nearly all of it in Bhadrak.
  "Not marked" never means dry.
- The answers come from satellite photos and a fixed rule, not from people or field visits.
  Photo and radar can be up to 24 hours apart, and water moves in that time.
- "Unusual water" is water outside the Copernicus map of usual water. That includes river
  channels that have moved, such as the Jamuna in Sirajganj, and small rivers that the map
  lacks. The scores measure finding open water, not only flooded fields.
- Squares were chosen towards floods, so in ordinary weeks a larger share of what it marks
  could be wrong. Only the dry months were checked, see above.
- Radar cannot see water under tall crops. Nothing here measures crop damage, depth or
  safe access.
- Both test splits are now seen. Any later model needs new test places or dates.
