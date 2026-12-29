"""Build the flood dataset for districts of India and Bangladesh: radar before and during the monsoon,
labelled from clear satellite photos.

Everything is open data that needs no account: Sentinel-1 RTC and Sentinel-2 from the
Microsoft Planetary Computer, and Copernicus flood maps for comparison. Only dates and
rectangles are sent. The split rules are recorded in docs/WATERTRACE_FLOOD_MODEL.md.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
from threading import Lock
import time

import cv2
import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from shapely.geometry import box, shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from watertrace import flood_fetch as gfm

API = 'https://planetarycomputer.microsoft.com/api/'
INDIA = {'katihar': (87.2, 25.2, 88.0, 25.9), 'bhagalpur': (86.5, 25.0, 87.2, 25.6), 'darbhanga': (85.8, 25.7, 86.6, 26.4),
         'gorakhpur': (83.0, 26.3, 83.8, 27.1), 'bahraich': (81.2, 27.0, 82.0, 27.8), 'ballia': (83.8, 25.5, 84.6, 26.1),
         'dhubri': (89.95, 25.7, 90.6, 26.4), 'barpeta': (90.7, 26.1, 91.5, 26.7), 'morigaon': (92.0, 26.1, 92.8, 26.7),
         'dhemaji': (94.2, 27.0, 95.0, 27.7), 'gurdaspur': (74.9, 31.7, 75.7, 32.3), 'kapurthala': (75.0, 31.0, 75.6, 31.5),
         'malda': (87.8, 24.6, 88.4, 25.2), 'bhadrak': (86.4, 20.7, 87.0, 21.2), 'kendrapara': (86.4, 20.2, 86.9, 20.7)}
BANGLADESH = {'kurigram': (89.4, 25.3, 89.95, 26.0), 'sirajganj': (89.4, 24.1, 90.0, 24.8), 'faridpur': (89.6, 23.1, 90.4, 23.8),
              'rajshahi': (88.2, 24.2, 88.9, 24.9), 'chandpur': (90.6, 23.1, 91.2, 23.8), 'sunamganj': (91.0, 24.6, 91.9, 25.15)}
REGIONS = INDIA | BANGLADESH  # Boxes around each district, so they include some of its neighbours.
UNSEEN = ('bhadrak', 'kendrapara', 'sunamganj')
VALID_YEAR, TEST_YEAR, YEARS = 2025, 2026, range(2019, 2027)
WET_SQUARES, OTHER_SQUARES = {'train': 2, 'valid': 2, 'test-2026': 3, 'test-unseen': 2}, 1  # Per district and year.
SIZE, PIXEL, COARSE = 512, 20, 320  # Pixels, metres, metres in the overview used to choose places.
FLOOD_PHOTOS, OTHER_PHOTOS = 4, 2  # Photos searched per district and year: with the most extra water, and at random.
PER_PHOTO, HOURS = 2, 24  # Squares taken from one photo, hours between photo and radar.
SELDOM = 25  # Water in under this percentage of 1984-2021 observations counts as unusual when choosing places.
NOT_WATER, WATER, WET, IGNORE = 0, 1, 2, 255
DARK = 1000  # Short-wave infrared below 0.10. Plants and soil are brighter, water hidden by algae is not.
CLOUDS, UNSURE = (3, 8, 9, 10), (0, 1, 2, 7)  # Sentinel-2 scene classes: clouds and their shadows; no data, faulty, dark, unclassified.


def squares(data, splits):
    """Records of the squares that also have their Copernicus layers, in a fixed order."""
    rows = [row for path in sorted(data.glob('*.json')) for row in json.loads(path.read_text())]
    return [row for row in rows if row['split'] in splits and (data / 'copernicus' / f"{row['id']}.npz").exists()]


def when(item):
    return datetime.fromisoformat(item['properties']['datetime'])


class Catalog:
    def __init__(self):
        self.client, self.tokens, self.lock, self.history = httpx.Client(timeout=60), {}, Lock(), {}

    def search(self, collection, bounds, start, end, query=None):
        body = {'collections': [collection], 'bbox': bounds, 'datetime': f'{start}T00:00:00Z/{end}T23:59:59Z', 'limit': 1000}
        response = self.client.post(API + 'stac/v1/search', json=body | ({'query': query} if query else {}))
        response.raise_for_status()
        return response.json()['features']

    def read(self, item, asset, grid, bands=1, **options):
        with self.lock:
            token, born = self.tokens.get(item['collection'], (None, -float('inf')))
            if time.monotonic() - born > 1200:
                response = self.client.get(API + 'sas/v1/token/' + item['collection'])
                response.raise_for_status()
                token = response.json()['token']
                self.tokens[item['collection']] = token, time.monotonic()
        return read(item['assets'][asset]['href'] + '?' + token, grid, bands, **options)


def read(url, grid, bands=1, **options):
    environment = dict(GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', GDAL_HTTP_TIMEOUT='30', GDAL_HTTP_MAX_RETRY='2')
    for attempt in range(3):
        try:
            with rasterio.Env(**environment), rasterio.open('/vsicurl/' + url, **options) as source, \
                    WarpedVRT(source, crs=grid.crs, transform=grid.transform, width=grid.width, height=grid.height,
                              resampling=Resampling.bilinear if options else Resampling.nearest) as view:
                return view.read(bands)
        except RasterioError:
            if attempt == 2:
                raise
            time.sleep(2 * attempt + 1)


def split_of(region, year, bounds):
    """Test places are never used for training, in any year. None: this place and year are not used."""
    if region in UNSEEN:
        return 'test-unseen'
    west, south, east, north = (int(edge // .25) for edge in bounds)
    held_out = {hashlib.sha256(f'{x},{y}'.encode()).digest()[0] % 10 < 3 for x in (west, east) for y in (south, north)}
    if len(held_out) == 2:
        return None  # Would touch both a test block and a training block.
    if held_out == {True}:
        return 'test-2026' if year == TEST_YEAR else None
    return None if year == TEST_YEAR else 'valid' if year == VALID_YEAR else 'train'


def label(green, near, short, scene, baseline):
    """Open water, clearly not open water, or wet and mixed ground. Clouds, their shadows and their edges are ignored."""
    offset = 1000 if baseline >= '04.00' else 0
    green, near, short = (np.maximum(band.astype(np.float32) - offset, 1) for band in (green, near, short))
    ndwi, mndwi = (green - near) / (green + near), (green - short) / (green + short)
    result = np.full(green.shape, WET, np.uint8)
    result[(mndwi > .1) & (ndwi > 0)] = WATER
    result[(mndwi < 0) & (ndwi < 0)] = np.where(short < DARK, IGNORE, NOT_WATER)[(mndwi < 0) & (ndwi < 0)]
    clouds = np.isin(scene, CLOUDS).astype(np.uint8)
    solid = cv2.morphologyEx(clouds, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))  # Single stray pixels are not clouds with a hazy edge.
    around = cv2.dilate(solid, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    result[(around > 0) | (clouds > 0) | np.isin(scene, UNSURE) | (green <= 1)] = IGNORE
    return result


def extra_water(photos):
    """Photos by how much more water they show than the driest photo of the same place that season, most first."""
    driest = {}
    for (tile, _), photo in photos.items():
        driest[tile] = min(driest.get(tile, 100), photo['properties']['s2:water_percentage'])
    return sorted(photos.items(), key=lambda p: driest[p[0][0]] - p[1]['properties']['s2:water_percentage'])


def candidates(catalog, region, year):
    """Clear 10 km squares seen by both satellites within a day, in random order."""
    bounds, season = REGIONS[region], (f'{year}-06-15', f'{year}-10-31')
    radar = gfm.group_passes(catalog.search('sentinel-1-rtc', bounds, *season))
    dry = gfm.group_passes(catalog.search('sentinel-1-rtc', bounds, f'{year}-03-01', f'{year}-05-31'))
    photos = {(i['properties']['s2:mgrs_tile'], when(i)): i for i in sorted(
        catalog.search('sentinel-2-l2a', bounds, *season, {'eo:cloud_cover': {'lt': 35}}), key=lambda i: i['id'])}
    history = {i['id']: i for i in catalog.search('jrc-gsw', bounds, '1984-01-01', '2021-12-31')}.values()
    area, found = box(*bounds), []
    rng = np.random.default_rng([year, list(REGIONS).index(region)])
    photos = {k: p for k, p in photos.items() if any(abs(when(g[0]) - when(p)) <= timedelta(hours=HOURS) for g in radar)}
    ranked = [photo for _, photo in extra_water(photos)]
    others = ranked[FLOOD_PHOTOS:]
    photos = ranked[:FLOOD_PHOTOS] + [others[i] for i in rng.permutation(len(others))[:OTHER_PHOTOS]]

    def outline(items):
        return unary_union([shape(i['geometry']) for i in items]).buffer(-.02)

    def look(photo):
        near = sorted((g for g in radar if abs(when(g[0]) - when(photo)) <= timedelta(hours=HOURS)), key=lambda g: abs(when(g[0]) - when(photo)))
        crs = f"EPSG:{photo['properties'].get('proj:epsg') or photo['properties']['proj:code'].split(':')[1]}"
        west, south, east, north = photo['assets']['B03'].get('proj:bbox') or photo['properties']['proj:bbox']
        step, count = COARSE, int((east - west) // (SIZE * PIXEL))
        side = SIZE * PIXEL // step
        grid = gfm.Grid(from_origin(west, north, step, step), count * side, count * side, crs)
        scene = catalog.read(photo, 'SCL', grid)
        tile = photo['properties']['s2:mgrs_tile']
        if tile not in catalog.history:
            catalog.history[tile] = np.maximum.reduce([np.where(o > 100, 0, o) for o in (catalog.read(i, 'occurrence', grid) for i in history)])
        occurrence, rows = catalog.history[tile], []
        for down in range(count):
            for across in range(count):
                window = np.s_[down * side:(down + 1) * side, across * side:(across + 1) * side]
                if np.isin(scene[window], CLOUDS).mean() > .15 or np.isin(scene[window], UNSURE).mean() > .25:
                    continue
                left, top = west + across * SIZE * PIXEL, north - down * SIZE * PIXEL
                edges = transform_bounds(crs, 'EPSG:4326', left, top - SIZE * PIXEL, left + SIZE * PIXEL, top)
                square, split = box(*edges), split_of(region, year, edges)
                if split is None or not area.contains(square):
                    continue
                during = next((g for g in near if outline(g).contains(square)), None)
                if during is None:
                    continue
                track = during[0]['properties']['sat:relative_orbit']
                before = next((g for g in reversed(dry) if g[0]['properties']['sat:relative_orbit'] == track and outline(g).contains(square)), None)
                if before is None:
                    continue
                unusual = float(((scene[window] == 6) & (occurrence[window] < SELDOM)).mean())
                rows.append({'region': region, 'year': year, 'split': split, 'crs': crs, 'left': left, 'top': top, 'bounds': [round(e, 5) for e in edges],
                             'unusual_water': round(unusual, 4), 'photo': photo, 'during': during, 'before': before})
        return rows
    with ThreadPoolExecutor(6) as pool:
        for rows in pool.map(look, photos):
            found += rows
    order = rng.permutation(len(found))
    return [found[i] for i in order]


def choose(found, split):
    """Squares with unusual water first, then any others. Each place once per year."""
    chosen, used, per_photo = [], set(), {}
    wet = [c for c in found if c['unusual_water'] >= .01]
    for pool, limit in ((wet, WET_SQUARES[split]), (found, WET_SQUARES[split] + OTHER_SQUARES)):
        for chip in pool:
            place = tuple(round(edge, 2) for edge in chip['bounds'][:2])
            photo = chip['photo']['id']
            if len(chosen) >= limit:
                break
            if place not in used and per_photo.get(photo, 0) < PER_PHOTO:
                used.add(place)
                per_photo[photo] = per_photo.get(photo, 0) + 1
                chosen.append(chip)
    return chosen


def decibels(layers):
    power = np.stack(layers).astype(np.float32).max(0)
    return np.where(power > 0, 10 * np.log10(np.maximum(power, 1e-6)), np.nan).astype(np.float16)


def fetch(catalog, chip, folder):
    path = folder / f"{chip['id']}.npz"
    if path.exists():
        return True
    grid = gfm.Grid(from_origin(chip['left'], chip['top'], PIXEL, PIXEL), SIZE, SIZE, chip['crs'])
    square, photo = box(*chip['bounds']), chip['photo']
    try:
        layers = {name: catalog.read(photo, band, grid) for name, band in (('green', 'B03'), ('near', 'B08'), ('short', 'B11'), ('scene', 'SCL'))}
        layers['label'] = label(*layers.values(), photo['properties']['s2:processing_baseline'])
        if (layers['label'] == IGNORE).mean() > .6:
            return False
        for name in ('before', 'during'):
            scenes = [i for i in chip[name] if shape(i['geometry']).intersects(square)]
            # The first overview holds 20 m averages of the 10 m pixels.
            layers[name] = np.stack([decibels([catalog.read(i, band, grid, overview_level=0) for i in scenes]) for band in ('vv', 'vh')])
            if np.isfinite(layers[name]).mean() < .98:
                return False
        layers['photo'] = catalog.read(photo, 'visual', grid, [1, 2, 3])
    except (RasterioError, httpx.HTTPError, KeyError) as exc:
        print('skipped', chip['id'], type(exc).__name__, flush=True)
        return False
    return save(path, layers)


def save(path, layers):
    partial = path.with_suffix('.part')
    with partial.open('wb') as file:
        np.savez_compressed(file, **layers)
    partial.rename(path)
    return True


def compare(client, row, folder):
    """Save the usual rivers and ponds, and for test squares what Copernicus mapped from the same satellite pass."""
    path = folder / f"{row['id']}.npz"
    if path.exists():
        return True
    grid = gfm.grid_from_edges(row['left'], row['top'] - SIZE * PIXEL, row['left'] + SIZE * PIXEL, row['top'], row['crs'])
    instant, layers = datetime.fromisoformat(row['radar_time']), {}
    try:
        items = [i for i in gfm.search(client, row['bounds'], instant.date(), instant.date()) if abs(when(i) - instant) < timedelta(minutes=10)]
        for name in ('reference_water_mask', *(('ensemble_water_extent', 'ensemble_flood_extent', 'exclusion_mask') if row['split'].startswith('test') else ())):
            urls = sorted({i['assets'][name]['href'] for i in items if name in i['assets']})
            if not urls:
                print('no Copernicus map', row['id'], name, flush=True)
                return False
            layers[name] = (gfm.merge_tiles if name == 'reference_water_mask' else gfm.merge_scenes)([read(url, grid) for url in urls])
    except (RasterioError, httpx.HTTPError, KeyError) as exc:
        print('failed', row['id'], type(exc).__name__, flush=True)
        return False
    return save(path, layers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'data/flood-districts')
    parser.add_argument('--regions', nargs='+', choices=REGIONS, default=list(REGIONS))
    parser.add_argument('--years', nargs='+', type=int, choices=YEARS, default=list(YEARS))
    parser.add_argument('--copernicus', action='store_true', help='After building: add the Copernicus layers of every square')
    args = parser.parse_args()
    folder, catalog = args.output / 'chips', Catalog()
    if args.copernicus:
        rows = [row for path in sorted(args.output.glob('*.json')) for row in json.loads(path.read_text())]
        (args.output / 'copernicus').mkdir(exist_ok=True)
        with ThreadPoolExecutor(8) as pool:
            done = list(pool.map(lambda row: compare(catalog.client, row, args.output / 'copernicus'), rows))
        print(f'{sum(done)} of {len(rows)} squares have their Copernicus layers')
        return
    folder.mkdir(parents=True, exist_ok=True)
    for region in args.regions:
        for year in args.years:
            record = args.output / f'{region}-{year}.json'
            if record.exists():
                continue
            started, kept = time.perf_counter(), []
            found = candidates(catalog, region, year)
            for split in sorted({c['split'] for c in found}):
                for n, chip in enumerate(choose([c for c in found if c['split'] == split], split)):
                    chip['id'] = f'{region}-{year}-{split}-{n:02}'
                    kept.append(chip)
            with ThreadPoolExecutor(8) as pool:
                done = list(pool.map(lambda chip: fetch(catalog, chip, folder), kept))
            rows = [{**{k: v for k, v in c.items() if k not in ('photo', 'during', 'before')}, 'photo': c['photo']['id'], 'photo_time': c['photo']['properties']['datetime'],
                     **{name: [i['id'] for i in c[name]] for name in ('during', 'before')}, 'radar_time': c['during'][0]['properties']['datetime']}
                    for c, ok in zip(kept, done) if ok]
            record.write_text(json.dumps(rows, indent=1) + '\n')
            print(f'{region} {year}: {len(found)} candidates, {len(rows)} of {len(kept)} saved, {time.perf_counter() - started:.0f} s', flush=True)


if __name__ == '__main__':
    main()
