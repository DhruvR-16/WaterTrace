# WaterTrace

**After a flood, which fields should someone visit first?** WaterTrace answers that from free satellite data, on your own computer. It also includes a flood-mapping computer vision model that I built end to end: collecting the data, training, testing, and showing the results in the app.

![The dashboard: 10 of 15 fields in Bihar had flood water in August 2021](docs/images/dashboard.jpg)

## Run it

You need [Python 3.13](https://www.python.org/downloads/), Git and about 500 MB of disk space. No account, API key or GPU is needed, and the trained model is included.

**Mac or Linux**

```sh
git clone https://github.com/DhruvR-16/WaterTrace.git
cd WaterTrace
make start
```

**Windows** (not tested yet)

```bat
git clone https://github.com/DhruvR-16/WaterTrace.git
cd WaterTrace
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn watertrace.main:app --port 8000
```

Then open <http://127.0.0.1:8000>. It starts with a real flood in Bihar. To check fields with current data, press **New check** → **Use the 15 example fields** → **Live** → **Run check**, or drop in your own KML or GeoJSON file. Each check downloads the newest maps, so it is as fresh as the latest satellite pass, which can be a few days old. To update the app itself, run `git pull`.

## What it does

| Page | What you see |
|---|---|
| **Fields** | Your fields sorted into Visit, Call and No flood, on a map with a flood replay. Uses the Copernicus flood maps. Print the list or open it in Excel. |
| **Our model** | The model I trained beside Copernicus, on six real floods it had never seen. |
| **Radar images** | A tool for specialists to check one radar image by hand. |

## The computer vision model

![Our model beside the Copernicus map in Morigaon, Assam](docs/images/model.jpg)

- **Task:** mark open water on Sentinel-1 radar images, which work through cloud and at night.
- **Data:** I collected 307 squares of 10 × 10 km from floods in 15 districts of India and 6 of Bangladesh, 2021 to 2026. The labels come from clear satellite photos taken within a day of the radar.
- **Model:** a U-Net with a MobileNetV2 encoder (6.6 million parameters) that compares the monsoon image with one from the dry season. I trained five versions in PyTorch on a Kaggle GPU and kept the best.
- **Running it:** exported to ONNX and run by OpenCV, about 0.07 seconds per square on a laptop processor. The **Our model** page shows the saved results of the test; it does not run the model on new places yet.
- **Test:** scored once, on 84 squares it had never seen, by a rule written before the test.

| Share of open water found | Our model | Copernicus | Our marks that were right |
|---|---:|---:|---:|
| 2026 floods, new places | **80.2%** | 31.8% | 96.7% |
| Three districts never used in training | **46.9%** | 15.6% | 95.6% |

**Read this with care.** Much of the first gain is coverage: Copernicus gives no answer for land holding 57% of that water. On land both maps judge, they tie there (74.0% and 74.6%), and our model leads in the new districts (47.3% and 19.2%). It still misses about half of the water in new districts. The field check does not use it yet.

[Full results, every district and all limits](docs/WATERTRACE_FLOOD_MODEL.md) · [Data notebook](notebooks/1-flood-dataset.ipynb) · [Training notebook](notebooks/2-flood-training.ipynb)

## How it is built

```text
Field file + dates ──► Copernicus flood maps ──► ranked visit list ──► map, print, Excel

Sentinel-1 radar + Sentinel-2 photos ──► labelled squares ──► U-Net (PyTorch, Kaggle GPU)
                                          one-time test ◄── OpenCV ◄── ONNX file
```

Python, FastAPI, Rasterio, OpenCV 5, PyTorch, and plain JavaScript with no build step. Run every check with `.venv/bin/python -m pip install -r requirements-dev.txt` and then `make verify` (needs Node 22 or newer).

## Limits

- "No flood seen" never means dry. Shallow water, water under crops and small patches are often missed.
- Fields under 0.4 ha are too small for these satellites to call dry.
- Rice fields flooded on purpose can look like a flood, so check your crop calendar.
- Nothing here confirms crop damage, water depth or a safe road. No farmer or field visit has confirmed the results.
- A check sends the dates and a rough rectangle around your fields to public satellite catalogs. Field outlines and names stay on your computer.

This is a research prototype, not a warning system.

## More

[Manual](docs/WATERTRACE_MANUAL.md) · [Flood model](docs/WATERTRACE_FLOOD_MODEL.md) · [Architecture](docs/WATERTRACE_ARCHITECTURE.md) · [Engineering decisions](docs/WATERTRACE_ENGINEERING.md) · [Earlier detectors](docs/WATERTRACE_LEARNED_MODEL.md) and their [benchmark](docs/WATERTRACE_BENCHMARK.md) · [Security](SECURITY.md)

## Data and attribution

Flood maps, radar and photos: contains modified Copernicus Emergency Management Service information and modified Copernicus Sentinel data 2021–2026. Example field outlines: Wang et al. 2022, [10,000 Crop Field Boundaries across India](https://zenodo.org/records/7315090), CC BY 4.0; fifteen were selected, with their shapes unchanged. Radar for the flood model was processed by Microsoft Planetary Computer, CC BY 4.0.

Examples and evaluation use [Sen1Floods11](https://github.com/cloudtostreet/Sen1Floods11), Bonafilia, Tellman, Anderson & Issenberg (2020), Cloud to Street; contains modified Copernicus Sentinel data. Downloads are kept outside Git. The upstream repository's licensing/redistribution terms need confirmation before distributing its rasters or derived previews; public access alone is not a redistribution license. See [data provenance](docs/WATERTRACE_DATA.md). The repository's code license does not grant rights to third-party data.

This branch contains WaterTrace only. The previous ChartCourt project is recoverable from Git history at commit [`a424a54`](https://github.com/DhruvR-16/WaterTrace/tree/a424a549a8516a221f3a6a12539c96d023c4b3a2); its app, samples, tests and documents are no longer included in `main`.
