# WaterTrace technical design

## Intended job

Help a cooperative or NGO reviewer separate (1) areas with water-like evidence, (2) areas with insufficient evidence, and (3) areas with no substantial detected open-water signal. This is a proposed workflow, not a demonstrated customer outcome. No automatic farmer alerts, insurance decisions, interventions, or field visits occur.

## Implementation map

| Component | Responsibility |
|---|---|
| `watertrace/engine.py` | Bounded GeoTIFF decoding, georeferencing, classification, pair alignment, polygon summaries |
| `watertrace/detector.py` / `models/` | Learned v2 detector: shared preprocessing, tiled OpenCV DNN inference, abstention; weights verified against their recorded SHA-256 before loading |
| `watertrace/service.py` | Detector selection, source hashes, dates, trace, PNG overlays and structured reports |
| `watertrace/decisions.py` | Versioned field-review gates; independent of frozen pixel classification |
| `watertrace/lab.py` | Allowlisted selected replays, post-inference reference scoring, synthetic contract exercises |
| `watertrace/main.py` / `limits.py` | Local API, multipart validation, admission and body limits, privacy-safe errors |
| `watertrace/catalog.py` | Three allowlisted historical examples and optical previews |
| `watertrace/exports.py` | Image-free GeoJSON review-zone handoff; parity-tested against the browser serializer |
| `watertrace/zone_input.py` | Shared bounded web/CLI GeoJSON parsing; rejects ambiguous keys, invalid Unicode, non-finite values and excessive nesting |
| `watertrace/field_input.py` | Field outlines from GeoJSON or KML: names, validity, projection and size checks |
| `watertrace/flood_fetch.py` | Copernicus flood maps for a padded area and dates; keeps every pass that shows some field and marks what it missed; adds our model's water, or continues without it if that fails |
| `watertrace/radar_fetch.py` | Finds the Sentinel-1 image behind each pass and the last dry-season image of the same track, and runs our model on the pair; the dataset script reads radar with the same code. With `flood_fetch.py`, the app's only outbound network code |
| `watertrace/flood.py` | Combines flood, exclusion and usual-water layers with our model's water, which can only add flood; ranks fields and explains each rank |
| `watertrace/examples/` / `scripts/fetch_flood_case.py` | The example that ships with the app, 15 real fields in the August 2021 Ganga flood in Bihar, and the script that made it |
| `watertrace/flood_model.py` | Our flood model v3, run by OpenCV; used by the field check and by its evaluation |
| `watertrace/static/flood-model.*` | Our model page (`/model`): saved test results beside Copernicus |
| `scripts/build_flood_dataset.py`, `train_flood_model.py`, `evaluate_flood_model.py`, `render_flood_examples.py` | Data, training, one-time test and page pictures of flood model v3 |
| `watertrace/static/dashboard.*` | Dashboard (`/`): New check panel with upload and dates, step-by-step progress (polled from `/api/flood/progress/{run}`, held in memory only while a check runs), field list, water chart, print, CSV, Accuracy and Help |
| `watertrace/static/map.js` | The dashboard's canvas map: pan, zoom, replay, field numbers that group when they are close |
| `watertrace/static/base.css` | Colours, top bar and buttons shared by both pages |
| `watertrace/static/index.html`, `app.js`, `style.css` | Radar workspace (`/radar`): buildless UI, map/zone selection, drawing/import, in-memory human review and JSON/GeoJSON export |
| `watertrace/cli.py` | Same analysis without a browser; private no-overwrite output |
| `scripts/evaluate_watertrace.py` | Separate independent-label scoring; never imported by inference |
| `scripts/train_watertrace_model.py` | Offline training, calibration and ONNX export from train/valid only; needs `requirements-train.txt`, never imported by the app |
| `watertrace/pair_search.py` / `scripts/prepare_watertrace_pair.py` | Bounded provider-specific metadata shortlist, explicit acquisition approval and quality-preserving crop conversion; no autonomous interventions |

## Fixed v1 image policy

1. Read exactly two north-up georeferenced VV/VH bands in dB. Reject unsupported formats, missing CRS, oversized extents and insufficient valid pixels. Plausible negative values do not prove correct calibration.
2. Preserve NoData, non-finite and out-of-range pixels. Fill invalid pixels with a median only for the filtering operation; erode the valid neighborhood so the fill never becomes assessed evidence.
3. Apply OpenCV 3×3 median filtering independently to each polarization.
4. Quantize a fixed −40 to +5 dB range and compute Otsu thresholds. Bound VV to [−22, −12] dB and VH to [−30, −20] dB.
5. Water-like: both filtered bands below their thresholds minus 1.5 dB. No-water signal: both above their thresholds plus 1.5 dB. All disagreement stays unknown.
6. OpenCV connected-components analysis removes water components under nine pixels **to unknown, not to dry**. Eight-neighbor connectivity is used.
7. If an earlier image exists, enforce exactly matching CRS, grid, dimensions, ordered dates, and user confirmation of acquisition compatibility. New-water candidates require earlier no-water / current water; earlier unknown does not qualify. Repeat-water means observed at both endpoints, not continuous inundation.

The v1 heuristic is transparent and fast, but not a learned model or calibrated confidence score. OpenCV is substantive: median filtering, Otsu, valid-neighborhood erosion, connected components and visualization encoding execute in the actual inference path. The current distribution reports OpenCV 5.0.0. No COOL backend or Graviton run has been verified.

## Learned v2 image policy

1. Apply steps 1 and 2 above unchanged: the same admission rules, and the same refusal to assess pixels touching invalid input.
2. Normalize VV and VH with training-split statistics and add a validity channel. `prepare` is the single implementation used by both training and inference, so preprocessing cannot drift between them.
3. Run a compact U-Net through OpenCV DNN on 512×512 tiles. Larger scenes use overlapping tiles and cut mid-overlap, so no seam sits at a tile edge. Smaller scenes are padded with pixels marked invalid.
4. Calibrate the logit with two validation-fitted parameters. Probabilities inside the abstention band are unknown.
5. Pixels whose filtered VV, VH or VV−VH is outside the training range are unknown, however confident the network is.
6. Water components under nine pixels become unknown, as in v1. Pair comparison (step 7) is identical and applies one detector to both dates.

Missing or altered weights fail closed with an explicit error; the app never silently switches detector. Every report names its detector policy, and v2 reports also carry the model digest, so notes cannot be restored onto a result from a different model. See the [protocol and model card](WATERTRACE_LEARNED_MODEL.md).

`run_analysis` defaults to v1 so saved reports and the prepared pair replay exactly. The app and CLI choose their detector explicitly through `DEFAULT_DETECTOR`.

## Geographic accounting

Paired reports include a separate categorical preview of all nine earlier/current state combinations. Current unknown stays unknown even if earlier water was detected. Current water with unknown earlier state is explicitly distinct from new water. The frontend's radar wipe reveals the same-grid earlier image over the current one at the same fixed dB scale; classification overlays are disabled during the wipe. Neither view changes the current inspection queue or classification. The real [Beira replay](WATERTRACE_PAIR_CASE.md) checks this pipeline but has no independent temporal accuracy labels.

PROJ converts geographic polygons to the input grid. Shapely validates simple exterior-only polygons, then clips to the scene. Rasterio uses pixel-center inclusion. Areas use WGS84 geodesic cell areas, calculated at each row's center and replicated across the short row; this is an approximation on projected grids. Overlapping review zones are not disjoint and must not be summed as unique affected land. Scene totals describe the whole image, not only imported zones.

Before raster processing, web and CLI paths share `load_zones`: at most 200 KB, UTF-8 decoded input, unique keys, finite JSON values and maximum depth 32. Iterative metadata validation and caught parser recursion errors prevent deeply nested payloads from becoming server errors. The engine separately rejects numeric conversion overflow and non-UTF-8-serializable zone labels, including direct Python callers. Only `type` and validated `coordinates` are retained in report geometry, avoiding arbitrary metadata passthrough. These changes do not alter classification of valid numeric inputs.

Default zones are an explicitly illustrative 3×3 grid. Real field ownership, crop type and crop boundaries are not inferred. Under-25-pixel zones, over-30%-unknown zones, clipped zones and rice/paddy context receive caution reasons. Water at or above 5% of the overlap sends a zone to the water queue; otherwise uncertainty/context issues send it to uncertainty review. The 5% threshold is a workflow heuristic, not a proven agronomic threshold. High-water zones may still have substantial uncertainty; both values remain visible.

The additive `review-gates-v3` decision distinguishes a pixel measurement from a whole-field interpretation. Insufficient resolution/coverage takes precedence, followed by explicit rice/paddy context, incomplete baselines for currently observed water, repeated water without new candidates, water candidates and low signal. It always withholds crop-damage, water-depth, continuous-duration and access-safety claims. Engine reasons preserve an insufficient-coverage gate even if display rounding reaches 70%. This is a review policy, not a calibrated confidence model; the original water/uncertainty queue remains a signal index, not an actionable clearance.

Version 2 fixes the old 1%-missing-area blind spot. Zone `spatial_support.scene_clipped` is based on containment within the scene plus a `1e-7`-pixel coordinate-roundoff tolerance, not an allowed missing-area percentage. Any boundary beyond that tolerance fails the whole-zone gate. The stored `scene_overlap_fraction` is the continuous clipped/original polygon-area ratio in raster-grid coordinates, rounded to eight decimals. It is distinct from `coverage`, which measures assessed pixel-center hectares within the overlap; neither describes classification accuracy. The clipping gate uses the explicit boolean before fraction rounding and does not depend on English warning text. The old text check is retained as a conservative fallback. A fraction rounded to `1` cannot clear a true clipping flag. Full boundary extent remains in exports; hectare measurements still cover only included image pixels. The frozen pixel classifier is unchanged.

### Paired-evidence accounting

Reports and zones contain `temporal_support` under `paired-evidence-v1`; it is `null` without an earlier observation. Both dates are classified independently by the unchanged pixel policy. Area weights are the same geodesic hectare estimates as current-image summaries, restricted to a zone's included pixel centers when applicable.

- `paired_assessed_ha` counts pixels assessed at both dates. `paired_uncertain_ha` counts pixels unknown at either date. They partition scene/zone overlap, within rounding tolerance. `paired_assessed_fraction` uses total overlap hectares as its denominator, not the number of pixels.
- `water_without_baseline_ha` counts current water whose earlier class is unknown. Together with new-water candidates (earlier land) and repeated water (earlier water), it partitions current water, within rounding tolerance.
- `observed_water_baseline_fraction` is the fraction of current-water hectares with an assessed earlier state. `observed_water_baseline_complete` is an unrounded boolean calculated from the class masks. Both are null when no current water exists. Hectares round to three decimals and fractions to four; a zero area or fraction of one does not override a false completeness flag.
- Any current water lacking a baseline adds an explicit reason, even when a stronger coverage/paddy gate applies. Otherwise `baseline_required` takes precedence over repeated-water or water-candidate decisions. It preserves partial new/repeated measurements while withholding an interpretation of complete water change. No claim of no flooding, onset or continuous conditions follows from this accounting.

## Contracts

- `GET /api/health`: readiness, OpenCV version, local/container label, no COOL claim.
- `GET /api/examples`: allowlisted examples and local availability.
- `POST /api/examples/{id}/analyze` and `POST /api/lab/{id}/run` accept `?detector=learned|threshold`; `POST /api/analyze` takes the same value as a form field. Unavailable weights return 503. Synthetic lab exercises always use v1, because they test the rules around the detector.
- `POST /api/examples/{id}/analyze`: optional GeoJSON body; no arbitrary paths/URLs.
- `POST /api/analyze`: current TIFF; optional earlier TIFF; dates; same-orbit confirmation; optional GeoJSON.
- `GET /api/lab`: fixed cases and local availability. `POST /api/lab/{id}/run`: fixed inputs only, no body or client-supplied paths. Uses the same two-slot admission limit as analysis. Missing real data returns actionable 503; unknown IDs return 404.
- Lab reports add `lab` metadata and optional reference/error images after inference. Synthetic expected rejections return `kind: rejection_check` without images or summaries; the browser clears old results and disables export. Standard report export strips all preview images, retaining selection disclosures and reference provenance.
- JSON schema version `1.0`: source/reference, summary, zones, policy, trace, limitations and PNG previews. Exports omit previews. Human reviews are added only by the client and never overwrite algorithmic findings.
- Geographic handoff schema `geojson-review-v3`: a FeatureCollection of all review boundaries in longitude/latitude, not clipped pixel coordinates or water segmentation. Exterior winding is normalized counterclockwise per [GeoJSON polygon rules](https://www.rfc-editor.org/rfc/rfc7946.html#section-3.1.6); coordinates and boundary extent are otherwise unchanged. Feature properties include scene-overlap measurements, unknown area, review gate/reasons, withheld claims, source/reference digests and dates, and separate unverified human annotations. `watertrace` is a foreign metadata member retaining source CRS (not a GeoJSON CRS override), policies and lab/context disclosures. Consumers may ignore foreign members and array-valued properties; preserve the full review JSON too.
- `--format geojson` exposes the same handoff through the CLI, retaining private no-overwrite file creation. The default is the existing JSON report. Browser GeoJSON export captures the active draft and ignores queue filters, but does not clear the unexported-review flag: only the full JSON is accepted by **Restore notes**. GeoJSON may exceed the 200 KB polygon-import limit, and winding normalization can prevent an exact restoration-context match; keep original custom-zone inputs.
- Version 0.5 reports add `spatial_support` to each zone, flattened into `scene_clipped`, `scene_overlap_fraction`, `scene_overlap_fraction_basis`, and `boundary_tolerance_pixels` in GeoJSON. Missing support in older reports exports as null, never assumed full coverage. The new gate policy and zone metadata intentionally prevent automatic restoration of older notes onto a changed analysis; original review files remain available for manual reconciliation.
- Version 0.7 adds `temporal_support` at scene and zone levels. GeoJSON flattens zone temporal fields and exposes `temporal_policy`, retaining scene support in `watertrace` metadata. Missing/unpaired support remains null. Browser and Python export parity is tested on actual synthetic-pipeline reports. Changed zone context and `review-gates-v3` prevent silently restoring older annotations onto the new analysis; preserve old files for manual reconciliation.
- CLI publication stages complete UTF-8 output in a private same-directory temporary file, flushes/fsyncs it and exclusively hard-links the destination. A competing writer or pre-existing symlink produces exit 3; handled storage failures produce exit 2 without a partial report. Staging is removed on normal success/failure. Hard-link support is required; crash cleanup and directory-fsync/power-loss durability are not provided.

## Deliberate trade-offs

- No external map service: avoids keys and leaking user field coordinates. The radar page has selectable georeferenced overlays, and the dashboard pans and zooms one satellite photo of the checked area. Neither is a global basemap, and there is no place search. The dashboard fetches published Copernicus flood maps; it does not process live radar.
- No LLM: outputs follow inspectable policies; this is not claimed as an autonomous agent.
- No database: local images are not intentionally retained on the server; browser-session reviewer notes are temporary and must be exported. Drafts survive zone selection, and replacement/leave guards warn about unexported changes. A local JSON restoration flow validates an exact analysis-context match and restores only human notes. This is not automatic persistence or authenticated collaboration; both remain future work.
- Analysis replacement is transactional within page memory. A snapshot retains the previous accepted report, notes/dirty flag, selection/filter/layer and accepted input references while the old map is hidden. Request rejection, network failure, timeout, cancellation or a new-response rendering failure restores that state with an explicit **PREVIOUS RESULT** label. Partly rendered new results are cleared before rollback; a first failure leaves no exportable report. A late result after cancellation cannot commit. Pending unexported notes still participate in the leave warning. A successful new analysis commits new inputs and releases the snapshot. A completed synthetic rejection check is also a successful transition, intentionally clearing old evidence and notes without a usable map. Attempted inputs must be resubmitted after rollback; no automatic retry occurs.
- No automatic reprojection: silent resampling could conceal bad temporal pairing. Upstream calibration/alignment are explicit responsibilities.
- No cloud deployment now: locally bounded requests are not equivalent to production access control, resource isolation or operational reliability.

## Known scientific gaps

Radar shadow, smooth dry soil and permanent water can mimic flood water; vegetation and urban scattering can hide water. No terrain-shadow exclusion, crop mask, vegetation exclusion, permanent-water baseline or crop-stage context is applied. The uncertainty class does not capture all errors. Test results measure water segmentation, not the queue's usefulness. A real matched temporal pair, event-disjoint comparison against stronger published baselines, and review by remote-sensing/agricultural practitioners are required before operational claims.
