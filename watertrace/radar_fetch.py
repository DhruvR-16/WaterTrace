"""Run our flood model on the radar image behind each Copernicus pass.

Radar comes from the Microsoft Planetary Computer, which needs no account. Only dates and a padded
rectangle are sent. scripts/build_flood_dataset.py reads its training images with the same code.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Lock
import time

import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.errors import RasterioError
from rasterio.vrt import WarpedVRT
from shapely.geometry import box, shape
from shapely.ops import unary_union

from watertrace import flood_model

API = 'https://planetarycomputer.microsoft.com/api/'
RADAR_HOST = 'https://sentinel1euwestrtc.blob.core.windows.net/'
SAME_PASS = timedelta(minutes=10)


def when(item):
    return datetime.fromisoformat(item['properties']['datetime'])


def group_passes(items):
    """One satellite pass is delivered as several scenes, seconds apart."""
    groups = []
    for item in sorted(items, key=when):
        if groups and when(item) - when(groups[-1][-1]) < SAME_PASS:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


class Catalog:
    def __init__(self):
        self.client, self.tokens, self.lock = httpx.Client(timeout=60), {}, Lock()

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


def decibels(layers):
    power = np.stack(layers).astype(np.float32).max(0)
    return np.where(power > 0, 10 * np.log10(np.maximum(power, 1e-6)), np.nan).astype(np.float16)


def radar_image(catalog, scenes, grid):
    """VV and VH in decibels. The first overview holds 20 m averages of the 10 m pixels."""
    return np.stack([decibels([catalog.read(i, band, grid, overview_level=0) for i in scenes]) for band in ('vv', 'vh')])


def dry_season(start):
    """The last March to May that was over before these dates."""
    first = date.fromisoformat(start)
    year = first.year if first.month > 5 else first.year - 1
    return f'{year}-03-01', f'{year}-05-31'


def mark_water(grid, times, start, progress):
    """Open water on every pass, as WATER, NOT_SEEN or UNKNOWN. A pass without a usable pair of images stays UNKNOWN."""
    flood_model.load_model()  # Broken model files should stop this before any download.
    marked = np.full((len(times), grid.height, grid.width), flood_model.UNKNOWN, np.uint8)
    moments, bounds, area = [datetime.fromisoformat(t) for t in times], grid.bounds(), box(*grid.bounds())

    def track(scenes):
        return scenes[0]['properties']['sat:relative_orbit']

    def seen_share(scenes):
        return round(unary_union([shape(i['geometry']) for i in scenes]).intersection(area).area / area.area, 2)

    catalog = Catalog()
    with catalog.client, ThreadPoolExecutor(4) as pool:
        def passes(first, last):
            found = catalog.search('sentinel-1-rtc', bounds, first, last)
            if not all(i['assets'][band]['href'].startswith(RADAR_HOST) for i in found for band in ('vv', 'vh') if band in i['assets']):
                raise OSError('Unexpected download host.')
            return group_passes([i for i in found if {'vv', 'vh'} <= i['assets'].keys()])
        during = passes(moments[0].date(), moments[-1].date() + timedelta(days=1))
        dry = {}
        for scenes in passes(*dry_season(start)):  # Oldest first, so the last one with the best view is kept.
            if track(scenes) not in dry or seen_share(scenes) >= seen_share(dry[track(scenes)]):
                dry[track(scenes)] = scenes
        pairs = [(n, scenes) for n, moment in enumerate(moments) for scenes in during
                 if abs(when(scenes[0]) - moment) < SAME_PASS and track(scenes) in dry]
        progress(step='model', done=0, images=len(pairs))
        tracks = sorted({track(scenes) for _, scenes in pairs})
        before = dict(zip(tracks, pool.map(lambda one: radar_image(catalog, dry[one], grid), tracks)))

        def mark(pair):
            n, scenes = pair
            earlier = before[track(scenes)].astype(np.float32)
            water = flood_model.water_map(radar_image(catalog, scenes, grid).astype(np.float32), earlier)
            marked[n] = np.where(np.isfinite(earlier).all(0), water, flood_model.UNKNOWN)
        for done, _ in enumerate(pool.map(mark, pairs), 1):
            progress(step='model', done=done, images=len(pairs))
    return marked
