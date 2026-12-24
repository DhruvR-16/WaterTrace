"""Fetch the 2025 Beas flood from Copernicus and place sample plots. No account is needed.

Usage: python scripts/fetch_flood_case.py
Writes about 1 MB to ignored data/watertrace/flood-beas-2025 and never replaces an existing case.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2
import httpx
import numpy as np
import rasterio
from rasterio.warp import transform_bounds, transform_geom

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from watertrace.catalog import DATA
from watertrace.data_integrity import fingerprint
from watertrace.flood import CASE_ID, UNKNOWN
from watertrace.flood_fetch import NETWORK_ERRORS, SNAP, fetch_passes, grid_from_edges, read_layer

# Clearest Sentinel-2 view after the flood peak (23 September 2025). Shown to people, never used for ranking.
PHOTO = 'https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/43/R/EQ/2025/9/S2B_43REQ_20250923_0_L2A/TCI.tif'
WORLDCOVER = 'https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_N30E075_Map.tif'
CROPLAND = 40
BBOX = (75.0, 31.15, 75.2, 31.35)
START, END = '2025-08-10', '2025-09-25'
CRS = 'EPSG:32643'
PLOT_PIXELS = 10  # 200 m squares: 4 ha.
SEED = 2025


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
    grid = grid_from_edges(*(round(edge / SNAP) * SNAP for edge in transform_bounds('EPSG:4326', CRS, *BBOX)), CRS)
    with ThreadPoolExecutor(2) as pool, httpx.Client(timeout=60) as client:
        photo = pool.submit(read_layer, PHOTO, grid.finer(2), [1, 2, 3])
        cover = pool.submit(read_layer, WORLDCOVER, grid)
        found = fetch_passes(client, grid, START, END, needed=np.ones((grid.height, grid.width), bool), least_cover=.99)
    passes, times = found['passes'], found['times']
    fields = sample_fields((cover.result() == CROPLAND) & (found['usual_water'] == 0), grid.transform, CRS)
    save_case(target, passes, times, grid.transform, CRS, fields, photo.result().transpose(1, 2, 0),
              found['sources'] + [{'photo': PHOTO}, {'worldcover': WORLDCOVER}])
    print(json.dumps({'case': str(target), 'passes': [time[:10] for time in times], 'fields': len(fields['features']),
                      'bytes': sum(path.stat().st_size for path in target.iterdir())}))


if __name__ == '__main__':
    try:
        main()
    except FileExistsError as exc:
        raise SystemExit(str(exc))
    except (*NETWORK_ERRORS, ValueError) as exc:
        print(f'Flood case download failed ({type(exc).__name__}: {exc}). Nothing was saved; run it again.', file=sys.stderr)
        raise SystemExit(2)
