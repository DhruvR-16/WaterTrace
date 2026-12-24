"""Fetch the 2025 Beas flood from Copernicus and place sample plots. No account is needed.

Usage: python scripts/fetch_flood_case.py
Writes about 1 MB to ignored data/watertrace/flood-beas-2025 and never replaces an existing case.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2
import httpx
import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds, transform_geom

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from watertrace.catalog import DATA
from watertrace.data_integrity import fingerprint
from watertrace.flood import CASE_ID, UNKNOWN, pass_status

SEARCH = 'https://stac.eodc.eu/api/v1/search'
GFM_HOST = 'https://data.eodc.eu/'
# Clearest Sentinel-2 view after the flood peak (23 September 2025). Shown to people, never used for ranking.
PHOTO = 'https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/43/R/EQ/2025/9/S2B_43REQ_20250923_0_L2A/TCI.tif'
WORLDCOVER = 'https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_N30E075_Map.tif'
CROPLAND = 40
BBOX = (75.0, 31.15, 75.2, 31.35)
WINDOW = '2025-08-10T00:00:00Z/2025-09-25T00:00:00Z'
CRS, PIXEL = 'EPSG:32643', 20
PLOT_PIXELS = 10  # 200 m squares: 4 ha.
SEED = 2025


def search(client):
    response = client.get(SEARCH, params={'collections': 'GFM', 'bbox': ','.join(map(str, BBOX)), 'datetime': WINDOW, 'limit': 200})
    response.raise_for_status()
    catalog = response.json()
    if any(link.get('rel') == 'next' for link in catalog.get('links', [])):
        raise ValueError('The catalog answer is incomplete.')
    return catalog['features']


def group_passes(items):
    """One satellite pass is delivered as several scenes, seconds apart."""
    def when(item):
        return datetime.fromisoformat(item['properties']['datetime'])
    groups = []
    for item in sorted(items, key=when):
        if groups and when(item) - when(groups[-1][-1]) < timedelta(minutes=10):
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def merge_scenes(layers):
    """Where scenes overlap, keep marked (flooded or excluded) over unmarked, and either over missing."""
    stack = np.stack(layers)
    return np.where((stack == 1).any(0), 1, np.where((stack == 0).any(0), 0, UNKNOWN)).astype(np.uint8)


def field_feature(name, row, col, size, transform, crs):
    corners = [transform @ (col + dx * size, row + dy * size) for dx, dy in ((0, 0), (1, 0), (1, 1), (0, 1), (0, 0))]
    geometry = transform_geom(crs, 'EPSG:4326', {'type': 'Polygon', 'coordinates': [corners]})
    return {'type': 'Feature', 'properties': {'id': name, 'sample': True}, 'geometry': geometry}


def sample_fields(eligible, transform, crs, rows=6, cols=5):
    """One random all-cropland plot per cell of a coarse grid. Flood layers are deliberately not an input."""
    rng, features = np.random.default_rng(SEED), []
    height, width = eligible.shape[0] // rows, eligible.shape[1] // cols
    for top in range(0, height * rows, height):
        for left in range(0, width * cols, width):
            choices = [(r, c) for r in range(top, top + height - PLOT_PIXELS + 1, PLOT_PIXELS)
                       for c in range(left, left + width - PLOT_PIXELS + 1, PLOT_PIXELS)
                       if eligible[r:r + PLOT_PIXELS, c:c + PLOT_PIXELS].all()]
            if choices:
                row, col = choices[rng.integers(len(choices))]
                features.append(field_feature(f'Plot {len(features) + 1:02d}', row, col, PLOT_PIXELS, transform, crs))
    return {'type': 'FeatureCollection', 'features': features}


def read_layer(url, transform, width, height, bands=1):
    options = dict(GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', GDAL_HTTP_TIMEOUT='30', GDAL_HTTP_MAX_RETRY='2')
    with rasterio.Env(**options), rasterio.open('/vsicurl/' + url) as source, \
            WarpedVRT(source, crs=CRS, transform=transform, width=width, height=height) as view:
        return view.read(bands)


def save_case(target, passes, times, transform, crs, fields, photo, sources):
    """Publish the whole case at once, so an interrupted download leaves nothing behind."""
    if target.exists():
        raise FileExistsError(f'{target} already exists; move it aside to fetch again.')
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix='.watertrace-', suffix='.tmp') as staging:
        folder = Path(staging) / 'case'
        folder.mkdir()
        with rasterio.open(folder / 'flood.tif', 'w', driver='GTiff', count=len(passes), height=passes.shape[1], width=passes.shape[2],
                           dtype='uint8', nodata=UNKNOWN, crs=crs, transform=transform, compress='deflate') as output:
            output.write(passes)
        (folder / 'fields.geojson').write_text(json.dumps(fields, indent=1) + '\n')
        if not cv2.imwrite(str(folder / 'photo.jpg'), photo[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, 85]):
            raise OSError('Photo could not be written.')
        files = {path.name: fingerprint(path) for path in sorted(folder.iterdir())}
        (folder / 'manifest.json').write_text(json.dumps({'case': CASE_ID, 'times': times, 'sources': sources, 'files': files}, indent=1) + '\n')
        os.rename(folder, target)


def main():
    target = DATA / CASE_ID
    if target.exists():
        raise FileExistsError(f'{target} already exists; move it aside to fetch again.')
    west, south, east, north = (round(edge / 200) * 200 for edge in transform_bounds('EPSG:4326', CRS, *BBOX))
    transform, width, height = from_origin(west, north, PIXEL, PIXEL), (east - west) // PIXEL, (north - south) // PIXEL
    with httpx.Client(timeout=60) as client:
        groups = group_passes(search(client))

    def layer(url):
        if not url.startswith(GFM_HOST):
            raise ValueError('Unexpected download host.')
        return read_layer(url, transform, width, height)

    def layers(items, asset):
        return [layer(url) for url in sorted({item['assets'][asset]['href'] for item in items})]

    with ThreadPoolExecutor(5) as pool:
        photo = pool.submit(read_layer, PHOTO, from_origin(west, north, PIXEL / 2, PIXEL / 2), width * 2, height * 2, [1, 2, 3])
        cover = pool.submit(read_layer, WORLDCOVER, transform, width, height)
        merged = list(pool.map(lambda items: merge_scenes(layers(items, 'ensemble_flood_extent')), groups))
        # Partial passes would make fields differ in how often they were looked at.
        full = [(items, extent) for items, extent in zip(groups, merged) if (extent != UNKNOWN).mean() >= .99]
        if not full:
            raise ValueError('No complete satellite pass was found.')
        excluded = list(pool.map(lambda pair: merge_scenes(layers(pair[0], 'exclusion_mask')), full))
        monthly = {items[0]['assets']['reference_water_mask']['href'] for items, _ in full}
        usual = dict(zip(monthly, pool.map(layer, monthly)))
    waters = [usual[items[0]['assets']['reference_water_mask']['href']] for items, _ in full]
    passes = np.stack([pass_status(extent, mask, water) for (_, extent), mask, water in zip(full, excluded, waters)])
    fields = sample_fields((cover.result() == CROPLAND) & (np.maximum.reduce(waters) == 0), transform, CRS)
    times = [items[0]['properties']['datetime'] for items, _ in full]
    assets = ('ensemble_flood_extent', 'exclusion_mask', 'reference_water_mask')
    sources = [{'time': time, 'items': [{'id': item['id'], **{asset: item['assets'][asset]['href'] for asset in assets}} for item in items]}
               for time, (items, _) in zip(times, full)] + [{'photo': PHOTO}, {'worldcover': WORLDCOVER}]
    save_case(target, passes, times, transform, CRS, fields, photo.result().transpose(1, 2, 0), sources)
    print(json.dumps({'case': str(target), 'passes': [time[:10] for time in times], 'fields': len(fields['features']),
                      'bytes': sum(path.stat().st_size for path in target.iterdir())}))


if __name__ == '__main__':
    try:
        main()
    except FileExistsError as exc:
        raise SystemExit(str(exc))
    except (httpx.HTTPError, RasterioError, OSError, KeyError, ValueError) as exc:
        print(f'Flood case download failed ({type(exc).__name__}: {exc}). Nothing was saved; run it again.', file=sys.stderr)
        raise SystemExit(2)
