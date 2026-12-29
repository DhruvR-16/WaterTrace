"""Local review workspace. Public hosting requires a separate access-control review."""
import logging
import os
import re
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit

import cv2
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.middleware.trustedhost import TrustedHostMiddleware

from watertrace import __version__
from watertrace.catalog import examples, find_example, optical_preview, radar_path
from watertrace import detector as learned
from watertrace.detector import DEFAULT_DETECTOR, ModelUnavailable
from watertrace.engine import InvalidRaster, MAX_BYTES
from watertrace.field_input import FieldInputError, MAX_FIELD_BYTES, parse_fields
from watertrace.flood import FloodCaseUnavailable, flood_report, load_case
from watertrace.flood_fetch import FloodRequestError, NETWORK_ERRORS, fetch_case
from watertrace.limits import RequestLimits
from watertrace.service import DETECTORS, run_analysis
from watertrace.lab import cases, case_by_id, run_case
from watertrace.zone_input import load_zones, MAX_ZONE_BYTES

STATIC = Path(__file__).parent / "static"
EXAMPLE = Path(__file__).parent / "examples"
SLOTS = BoundedSemaphore(2)
RUNS = {}  # Current step of each field check that is running; at most two.
app = FastAPI(title="WaterTrace", version=__version__, description="Satellite surface-water evidence and human inspection review. Not emergency guidance.")
app.add_middleware(RequestLimits)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"])


@app.middleware("http")
async def boundaries(request, call_next):
    origin = request.headers.get("origin")
    allowed_origin = True
    if origin is not None:
        try:
            parsed = urlsplit(origin)
            allowed_origin = (parsed.scheme in ('http', 'https') and parsed.scheme == request.url.scheme
                and parsed.netloc == request.headers.get('host') and not parsed.path
                and not parsed.query and not parsed.fragment and parsed.username is None)
        except ValueError:
            allowed_origin = False
    if request.method == "POST" and not allowed_origin:
        response = JSONResponse({"detail":"Cross-origin analysis requests are not allowed."}, 403)
    else:
        response = await call_next(request)
    response.headers.update({"X-Content-Type-Options":"nosniff", "Referrer-Policy":"no-referrer", "X-Frame-Options":"DENY", "Cache-Control":"no-store",
        "Content-Security-Policy":"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
    return response


@app.get("/")
@app.get("/fields")  # Earlier addresses of this page.
@app.get("/map")
def dashboard():
    return FileResponse(STATIC / "dashboard.html")


@app.get("/model")
def model_page():
    return FileResponse(STATIC / "flood-model.html")


@app.get("/radar")
def radar_page():
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    if not (learned.MODELS / f"{learned.LEARNED_POLICY}.onnx").is_file():  # Its weights are not distributed.
        page = page.replace('<option value="learned">Experimental · v2</option>', "")
    return HTMLResponse(page)


@app.get("/api/flood")
def flood_fields():
    try:
        return flood_report(load_case(EXAMPLE))
    except FloodCaseUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


@app.get("/api/flood/progress/{run}")
def flood_progress(run: str):
    return RUNS.get(run, {})


def rank_own_fields(raw, start, end, run=None):
    if not SLOTS.acquire(False):
        raise HTTPException(429, "Two analyses are already running. Please retry shortly.")

    def progress(**now):
        if run:
            RUNS[run] = {"fields": len(collection["features"]), **now}
    try:
        collection = parse_fields(raw)
        case = fetch_case(collection, start, end, progress)
        progress(step="compare")
        return flood_report(case)
    except (FieldInputError, FloodRequestError) as exc:
        raise HTTPException(422, str(exc)) from None
    except NETWORK_ERRORS as exc:
        logging.getLogger(__name__).warning("Flood maps could not be downloaded (%s)", type(exc).__name__)
        raise HTTPException(502, "The Copernicus flood maps could not be downloaded. Check the internet connection and try again.") from None
    except Exception as exc:
        logging.getLogger(__name__).error("Field ranking failed (%s)", type(exc).__name__)
        raise HTTPException(500, "Ranking failed. No result was produced.") from None
    finally:
        RUNS.pop(run, None)
        SLOTS.release()


@app.post("/api/flood")
async def rank_uploaded_fields(request: Request):
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(415, "Send the field file as multipart/form-data.")
    async with request.form(max_files=1, max_fields=2, max_part_size=1_000) as form:
        upload = form.get("fields")
        if set(form) != {"fields", "start", "end"} or len(form.multi_items()) != 3 or not isinstance(upload, UploadFile):
            raise HTTPException(422, "Choose a field file and two dates.")
        raw = await upload.read(MAX_FIELD_BYTES + 1)
        run = request.headers.get("x-watertrace-run", "")
        return await run_in_threadpool(rank_own_fields, raw, form["start"], form["end"], run if re.fullmatch(r"[0-9a-f-]{36}", run) else None)


@app.get("/api/health")
def health():
    return {"status":"ok", "version":__version__, "opencv":cv2.__version__, "deployment":os.getenv("WATERTRACE_DEPLOYMENT","local"),
            "demo_ready":all(item["available"] for item in examples()), "cool_verified":False}


@app.get("/api/examples")
def list_examples():
    return examples()


@app.get('/api/lab')
def list_lab():
    return cases()


@app.post('/api/lab/{identifier}/run')
async def analyze_lab(identifier: str, request: Request, detector: str = DEFAULT_DETECTOR):
    if case_by_id(identifier) is None:
        raise HTTPException(404,'Lab case not found.')
    if detector not in DETECTORS:
        raise HTTPException(422,"Choose the 'learned' or 'threshold' detector.")
    if await request.body():
        raise HTTPException(422,'Lab cases have fixed inputs; no custom payload is accepted.')
    def bounded_case():
        if not SLOTS.acquire(False):raise HTTPException(429,'Two analyses are already running. Please retry shortly.')
        try:
            return run_case(identifier, detector)
        except FileNotFoundError:
            raise HTTPException(503,'Download the regional replay cases: python scripts/fetch_watertrace_data.py --split lab') from None
        except InvalidRaster as exc:
            raise HTTPException(422,str(exc)) from None
        except ModelUnavailable as exc:
            raise HTTPException(503,f'{exc} Restore them or choose the threshold detector.') from None
        except Exception as exc:
            logging.getLogger(__name__).error('Lab failed (%s)',type(exc).__name__)
            raise HTTPException(500,'Lab analysis failed. No result was produced.') from None
        finally:
            SLOTS.release()
    return await run_in_threadpool(bounded_case)


def execute(raw, **kwargs):
    if not SLOTS.acquire(False):
        raise HTTPException(429, "Two analyses are already running. Please retry shortly.")
    try:
        return run_analysis(raw, **kwargs)
    except InvalidRaster as exc:
        raise HTTPException(422, str(exc)) from None
    except ModelUnavailable as exc:
        raise HTTPException(503, f"{exc} Restore them or choose the threshold detector.") from None
    except Exception as exc:
        logging.getLogger(__name__).error("Analysis failed (%s)", type(exc).__name__)
        raise HTTPException(500, "Analysis failed. No result was produced.") from None
    finally:
        SLOTS.release()


def parse_zones(text):
    if not text:
        return None
    try:
        raw = text.encode('utf-8') if isinstance(text, str) else text
        if len(raw) > MAX_ZONE_BYTES:
            raise HTTPException(413, "Zone GeoJSON exceeds 200 KB.")
        return load_zones(raw)
    except (InvalidRaster, UnicodeError):
        raise HTTPException(422, "Zones must be UTF-8 GeoJSON with unique keys, finite values and nesting of at most 32 levels.") from None


@app.post("/api/examples/{identifier}/analyze")
async def analyze_example(identifier: str, request: Request, detector: str = DEFAULT_DETECTOR):
    item = find_example(identifier)
    if not item:
        raise HTTPException(404, "Example not found.")
    if not radar_path(item).is_file():
        raise HTTPException(503, "Download the public demo first: python scripts/fetch_watertrace_data.py --split demo")
    raw_body = await request.body()
    zones = parse_zones(raw_body) if raw_body else None
    def example_result():
        try:
            raw = radar_path(item).read_bytes()
        except OSError:
            raise HTTPException(503, 'Example radar is unavailable; restore the local demo data.') from None
        return execute(raw, name=item['title'], observed_on=item['date'], zones=zones, detector=detector)
    result = await run_in_threadpool(example_result)
    try:
        result["images"]["optical"] = await run_in_threadpool(optical_preview, item)
    except Exception as exc:
        logging.getLogger(__name__).warning('Optional optical preview unavailable (%s)', type(exc).__name__)
        result['images']['optical'] = None
    result["context"] = {"dataset":"Sen1Floods11 v1.1", "chip":item["chip"], "source":"https://github.com/cloudtostreet/Sen1Floods11",
                         "attribution":"Bonafilia, Tellman, Anderson & Issenberg (2020), Cloud to Street. Contains modified Copernicus Sentinel data.",
                         "optical_date":item["optical_date"], "optical_status":"available" if result['images']['optical'] else "unavailable",
                         "optical_use":"Visual context only; no cloud mask applied, not used for classification.",
                         "historical":True, "split":"training example; not held-out evaluation"}
    return result


@app.post("/api/analyze")
async def analyze_upload(request: Request):
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(415, "Upload GeoTIFF files as multipart/form-data.")
    async with request.form(max_files=2, max_fields=6, max_part_size=200_000) as form:
        allowed = {"current", "reference", "observed_on", "reference_on", "same_orbit", "zones", "detector"}
        if any(key not in allowed for key in form) or len(form.multi_items()) != len(form):
            raise HTTPException(422, "Unexpected or duplicate form fields.")
        current, earlier = form.get("current"), form.get("reference")
        if not isinstance(current, UploadFile) or (earlier is not None and not isinstance(earlier, UploadFile)):
            raise HTTPException(422, "Choose a current VV/VH GeoTIFF and optionally an earlier GeoTIFF.")
        for key in ("observed_on", "reference_on", "same_orbit", "zones", "detector"):
            if key in form and not isinstance(form[key], str):
                raise HTTPException(422, "Metadata fields must be text.")
        raw = await current.read(MAX_BYTES+1)
        reference = await earlier.read(MAX_BYTES+1) if earlier else None
        if len(raw) > MAX_BYTES or (reference is not None and len(reference) > MAX_BYTES):
            raise HTTPException(413, "Each GeoTIFF must be no larger than 24 MiB.")
        return await run_in_threadpool(execute, raw, name="Uploaded study area", observed_on=form.get("observed_on") or None,
            reference_raw=reference, reference_on=form.get("reference_on") or None, same_orbit=form.get("same_orbit") == "true", zones=parse_zones(form.get("zones")),
            detector=form.get("detector") or DEFAULT_DETECTOR)


app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
