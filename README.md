# WaterTrace

WaterTrace uses satellite data to answer one question: after a flood, which fields should someone visit first?

It has two parts:

1. **A web app** that runs on your own computer. Give it field outlines and dates, and it returns a ranked list of fields to visit, on a map.
2. **A computer vision model** that finds open water in radar images. I built it end to end: collected the data, trained it, tested it on places it had never seen, and published the results, including where it fails.

[![Preview: the flood replay in Bihar, a field that only my model marked as flooded, and my model beside the Copernicus map](docs/images/demo.webp)](https://cdn.jsdelivr.net/gh/DhruvR-16/WaterTrace@b1cad96/docs/demo.mp4)

**[Watch the full demo](https://cdn.jsdelivr.net/gh/DhruvR-16/WaterTrace@b1cad96/docs/demo.mp4)** (1 min 36 s, no sound). It is a recording of the real app. The wait during the field check is sped up 5 times.

## Quick start

You need [Python 3.13](https://www.python.org/downloads/), Git, an internet connection and about 500 MB of disk space. There is no account, API key or GPU to set up. The trained model is included.

**Mac or Linux**

```sh
git clone https://github.com/DhruvR-16/WaterTrace.git
cd WaterTrace
make start
```

**Windows** (these steps have not been tested yet)

```bat
git clone https://github.com/DhruvR-16/WaterTrace.git
cd WaterTrace
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn watertrace.main:app --port 8000
```

Open <http://127.0.0.1:8000>. The app starts with a real example, the August 2021 Ganga flood in Bihar. Press Ctrl+C in the terminal to stop it.

### Check fields with current data

1. Press **New check**.
2. Drop in a KML or GeoJSON file of your fields, or choose **Use the 15 example fields**.
3. Choose **Live, last 30 days** or **A past flood**.
4. Press **Run check**.

Each check downloads the newest flood maps and radar images, runs the model on your computer, and takes about a minute. The result is as recent as the last satellite pass, which can be a week old. Run `git pull` to update the app itself.

## What is in the app

| Page | Purpose |
|---|---|
| Fields | Sorts fields into Visit, Call and No flood, using Copernicus flood maps and my model. Replays the flood on the map, prints the visit list and exports a spreadsheet. |
| Our model | Compares my model with the Copernicus map on six test squares, with the full test scores. |
| Radar images | Lets a specialist inspect a single radar image by hand. |

## The model

![My model beside the Copernicus flood map in Morigaon, Assam](docs/images/model.jpg)

| | |
|---|---|
| Task | Mark open water in Sentinel-1 radar images, which work through cloud and at night |
| Input | Two images of the same place: one from the monsoon, one from the dry season |
| Network | U-Net with a MobileNetV2 encoder that starts from ImageNet weights, 6.6 million parameters |
| Dataset | 307 squares of 10 x 10 km from 21 farming districts in India and Bangladesh, 2021 to 2026 |
| Labels | Made by a fixed rule from clear Sentinel-2 photos taken within 24 hours of the radar |
| Training | Five versions in PyTorch on a Kaggle GPU; the best on 2025 data was kept |
| Running it | Exported to ONNX and run by OpenCV, about 0.07 seconds per square on an Apple M3 |

### Results

The model was scored once, on 84 squares it had never seen, against a pass rule written before the test. It passed on both sets. Copernicus is the public flood map made from the same satellite pass.

| Test set | Water found, my model | Water found, Copernicus | Correct marks, my model | Correct marks, Copernicus |
|---|---:|---:|---:|---:|
| 2026 floods, new places in known districts | **80.2%** | 31.8% | 96.7% | 97.9% |
| Three districts never used in training | **46.9%** | 15.6% | 95.6% | 97.3% |

How to read these numbers:

- Much of the first gain is coverage. Copernicus gives no answer for the land that holds 57% of that water.
- On land that both maps judge, they tie on the 2026 floods (74.0% and 74.6%). In the three new districts my model finds more (47.3% and 19.2%).
- In new districts the model still misses about half of the water.
- The model runs in every field check, next to Copernicus. It can add a field to the visit list, but it never calls a field dry. Water that only the model found is purple on the map.

The [model report](docs/WATERTRACE_FLOOD_MODEL.md) has the test rule, the score of every district and all limits. The full process is in two notebooks: [building the dataset](notebooks/1-flood-dataset.ipynb) and [training](notebooks/2-flood-training.ipynb).

## How the code is organised

| Path | Contents |
|---|---|
| `watertrace/` | The app: FastAPI server, field check, radar tools, and pages in plain JavaScript |
| `watertrace/models/` | The trained model and its settings |
| `notebooks/`, `scripts/` | Data collection, training and evaluation |
| `tests/` | Python and JavaScript tests |
| `docs/` | Manual, model report and design notes |

Built with Python, FastAPI, Rasterio, OpenCV, PyTorch and JavaScript. To run every check, install [Node.js](https://nodejs.org/) 22 or newer, then:

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
make verify
```

## Limits

WaterTrace is a research prototype, not a warning system.

- "No flood seen" does not mean dry. Shallow water, water under crops and small patches are often missed.
- Fields smaller than 0.4 hectares can show flood water, but the app never lists them as having no flood.
- My model was tested on June to October floods. In the dry months of 2026 it wrongly flagged 4 of 415 fields, where bare soil or a dense crop looked like water.
- Rice fields flooded on purpose can look like a flood.
- It cannot confirm crop damage, water depth or a safe road, and no field visit has confirmed its results.
- A check sends the dates and a rough rectangle around your fields to public satellite catalogs. Field outlines and names stay on your computer.

## Documentation

- [Manual](docs/WATERTRACE_MANUAL.md): every feature in detail
- [Model report](docs/WATERTRACE_FLOOD_MODEL.md): protocol, results and model card
- [Architecture](docs/WATERTRACE_ARCHITECTURE.md) and [engineering decisions](docs/WATERTRACE_ENGINEERING.md)
- [Earlier radar detectors](docs/WATERTRACE_LEARNED_MODEL.md) and their [benchmark](docs/WATERTRACE_BENCHMARK.md)
- [Security](SECURITY.md)

## Data and credits

- Flood maps, radar and photos, including the screenshots and the video: contains modified Copernicus Emergency Management Service information and modified Copernicus Sentinel data 2021–2026.
- Radar for the model: processed by [Microsoft Planetary Computer](https://planetarycomputer.microsoft.com/dataset/sentinel-1-rtc), CC BY 4.0.
- Example field outlines: Wang et al. 2022, [10,000 Crop Field Boundaries across India](https://zenodo.org/records/7315090), CC BY 4.0. Fifteen were selected, with their shapes unchanged.
- The earlier detectors were tested on [Sen1Floods11](https://github.com/cloudtostreet/Sen1Floods11) (Bonafilia et al. 2020). Its terms are unclear, so its images and the model trained on them are not included here. See [data provenance](docs/WATERTRACE_DATA.md).
