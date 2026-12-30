"""Download Copernicus flood maps for the area around some fields, and add what our own model sees.

Only a padded rectangle and the dates leave this computer, never field outlines or names.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import logging
import math
from typing import NamedTuple

import cv2
import httpx
import numpy as np
import rasterio
from affine import Affine
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from shapely.geometry import box, shape
from shapely.ops import unary_union

from watertrace.detector import ModelUnavailable
from watertrace.flood import NOT_COVERED, UNKNOWN, field_window, pass_status
from watertrace.radar_fetch import group_passes, mark_water

SEARCH = 'https://stac.eodc.eu/api/v1/search'
GFM_HOST = 'https://data.eodc.eu/'
PHOTO_SEARCH = 'https://earth-search.aws.element84.com/v1/search'
PHOTO_HOST = 'https://sentinel-cogs.s3.us-west-2.amazonaws.com/'
PIXEL, SNAP, MARGIN = 20, 200, 1500  # Metres.
LEAST = 24_000, 15_000  # Metres across and down, so a few small fields still get a map that fills the screen.
MAX_DAYS, MAX_PASSES, PHOTO_SIDE = 60, 40, 3200
LAYERS = ('ensemble_flood_extent', 'exclusion_mask', 'reference_water_mask')
NETWORK_ERRORS = (httpx.HTTPError, RasterioError, OSError, KeyError)


class FloodRequestError(ValueError):
    pass


class Grid(NamedTuple):
    transform: Affine
    width: int
    height: int
    crs: str

    def finer(self, factor):
        return Grid(self.transform @ Affine.scale(1 / factor), round(self.width * factor), round(self.height * factor), self.crs)

    def bounds(self):
        """West, south, east and north in degrees."""
        west, north = self.transform @ (0, 0)
        east, south = self.transform @ (self.width, self.height)
        return transform_bounds(self.crs, 'EPSG:4326', west, south, east, north)


def grid_from_edges(west, south, east, north, crs):
    return Grid(from_origin(west, north, PIXEL, PIXEL), round((east - west) / PIXEL), round((north - south) / PIXEL), crs)


def padded(low, high, least):
    extra = max(MARGIN, (least - (high - low)) / 2)
    return math.floor((low - extra) / SNAP) * SNAP, math.ceil((high + extra) / SNAP) * SNAP


def grid_around(collection):
    west, south, east, north = unary_union([shape(f['geometry']).envelope for f in collection['features']]).bounds
    zone = min(60, int(((west + east) / 2 + 180) // 6) + 1)
    crs = f'EPSG:{(32600 if south + north >= 0 else 32700) + zone}'
    left, bottom, right, top = transform_bounds('EPSG:4326', crs, west, south, east, north)
    (west, east), (south, north) = padded(left, right, LEAST[0]), padded(bottom, top, LEAST[1])
    return grid_from_edges(west, south, east, north, crs)


def search(client, bbox, start, end):
    response = client.get(SEARCH, params={'collections': 'GFM', 'bbox': ','.join(f'{edge:.4f}' for edge in bbox),
                                          'datetime': f'{start}T00:00:00Z/{end}T23:59:59Z', 'limit': 500})
    response.raise_for_status()
    catalog = response.json()
    if any(link.get('rel') == 'next' for link in catalog.get('links', [])):
        raise FloodRequestError('Too many flood maps match. Choose a shorter period or a smaller area.')
    return catalog['features']


def merge_scenes(layers):
    """Where scenes overlap, keep marked (flooded or excluded) over unmarked, and either over missing."""
    stack = np.stack(layers)
    return np.where((stack == 1).any(0), 1, np.where((stack == 0).any(0), 0, UNKNOWN)).astype(np.uint8)


def merge_tiles(layers):
    """Usual-water codes run from 0 to 2; keep the highest known one where map tiles overlap."""
    stack = np.stack(layers)
    known = stack != UNKNOWN
    return np.where(known.any(0), np.where(known, stack, 0).max(0), UNKNOWN).astype(np.uint8)


def read_layer(url, grid, bands=1):
    options = dict(GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', GDAL_HTTP_TIMEOUT='30', GDAL_HTTP_MAX_RETRY='2')
    with rasterio.Env(**options), rasterio.open('/vsicurl/' + url) as source, \
            WarpedVRT(source, crs=grid.crs, transform=grid.transform, width=grid.width, height=grid.height) as view:
        return view.read(bands)


def fetch_passes(client, grid, start, end, needed, progress):
    """Read every pass that shows some of the needed pixels."""
    progress(step='search')
    groups = group_passes(search(client, grid.bounds(), start, end))
    if not groups:
        raise FloodRequestError('Copernicus has no satellite pass over these fields in this period. Choose more days.')
    if len(groups) > MAX_PASSES:
        raise FloodRequestError(f'This period has {len(groups)} satellite passes; the limit is {MAX_PASSES}. Choose a shorter one.')

    extents, masks, waters = LAYERS

    def addresses(items, asset):
        return tuple(sorted({item['assets'][asset]['href'] for item in items}))

    def files_needed(chosen):
        """Flood maps of every pass, then masks and usual water for the chosen ones."""
        return (sum(len(addresses(items, extents)) for items in groups) + sum(len(items) for items in chosen)
                + sum(len(urls) for urls in {addresses(items, waters) for items in chosen}))

    read, total = [], files_needed(groups)

    def report():
        progress(step='maps', passes=len(groups), files=len(read), total=total)
    report()

    def layer(url):
        if not url.startswith(GFM_HOST):
            raise OSError('Unexpected download host.')
        data = read_layer(url, grid)
        read.append(url)
        report()
        return data

    def mask(item):
        if masks in item['assets']:
            return layer(item['assets'][masks]['href'])
        # A few records lack their mask. Flood is never marked on excluded land, so only "no flood" is in doubt.
        return np.where(layer(item['assets'][extents]['href']) == 1, 0, UNKNOWN)

    with ThreadPoolExecutor(8) as pool:
        merged = list(pool.map(lambda items: merge_scenes([layer(url) for url in addresses(items, extents)]), groups))
        covered = [(extent[needed] != UNKNOWN).mean() for extent in merged]
        full = [pair for *pair, share in zip(groups, merged, covered) if share > 0]
        if not full:
            raise FloodRequestError('No satellite pass covered these fields in this period. Choose more days.')
        total = files_needed([items for items, _ in full])  # Passes that missed the fields need no more files.
        excluded = list(pool.map(lambda pair: merge_scenes([mask(item) for item in pair[0]]), full))
        monthly = {addresses(items, waters) for items, _ in full}
        usual = dict(zip(monthly, pool.map(lambda urls: merge_tiles([layer(url) for url in urls]), monthly)))
    usual_water = [usual[addresses(items, waters)] for items, _ in full]
    return {'passes': np.stack([pass_status(extent, mask, water) for (_, extent), mask, water in zip(full, excluded, usual_water)]),
            'missing': np.stack([extent == UNKNOWN for _, extent in full]),
            'usual_water': np.maximum.reduce(usual_water), 'transform': grid.transform, 'crs': grid.crs,
            'times': [items[0]['properties']['datetime'] for items, _ in full],
            'sources': [{'time': items[0]['properties']['datetime'],
                         'items': [{'id': item['id'], **{asset: item['assets'][asset]['href'] for asset in LAYERS if asset in item['assets']}} for item in items]}
                        for items, _ in full]}


def photo_days(items, area):
    """Photo tiles of one day belong together. Days that show the whole area come first, the least cloudy leading."""
    days = {}
    for item in items:
        if item['assets']['visual']['href'].startswith(PHOTO_HOST):
            days.setdefault(item['properties']['datetime'][:10], []).append(item)

    def order(day):
        missing = 1 - unary_union([shape(item['geometry']) for item in days[day]]).intersection(area).area / area.area
        clouds = [item['properties']['eo:cloud_cover'] for item in days[day]]
        return (missing if missing > .01 else 0), sum(clouds) / len(clouds)
    return [(day, days[day]) for day in sorted(days, key=order)]


def find_photo(client, grid, start, end):
    """Least cloudy Sentinel-2 view from these dates or the month after. For orientation only, never for ranking."""
    until = min(date.fromisoformat(end) + timedelta(days=30), datetime.now(timezone.utc).date())
    try:
        response = client.post(PHOTO_SEARCH, json={
            'collections': ['sentinel-2-l2a'], 'bbox': grid.bounds(), 'datetime': f'{start}T00:00:00Z/{until}T23:59:59Z', 'limit': 60,
            'query': {'eo:cloud_cover': {'lt': 40}}, 'sortby': [{'field': 'properties.eo:cloud_cover', 'direction': 'asc'}]})
        response.raise_for_status()
        view = grid.finer(min(2, PHOTO_SIDE / max(grid.width, grid.height)))
        for taken, items in photo_days(response.json()['features'], box(*grid.bounds()))[:3]:
            with ThreadPoolExecutor(4) as pool:
                tiles = list(pool.map(lambda item: read_layer(item['assets']['visual']['href'], view, [1, 2, 3]), items))
            photo = np.maximum.reduce(tiles)  # Outside its own tile, a file reads as 0.
            if (photo.max(0) == 0).mean() < .5:
                written, encoded = cv2.imencode('.jpg', photo.transpose(1, 2, 0)[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, 85])
                if written:
                    return encoded.tobytes(), taken
    except (*NETWORK_ERRORS, ValueError):
        pass  # The ranking does not depend on the photo.
    return None, None


def check_dates(start, end):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise FloodRequestError('Choose a first and last date.') from None
    if last < first:
        raise FloodRequestError('The last date is before the first date.')
    if first.year < 2015:
        raise FloodRequestError('Copernicus flood maps start in 2015.')
    if first > datetime.now(timezone.utc).date():
        raise FloodRequestError('These dates are in the future.')
    if (last - first).days > MAX_DAYS:
        raise FloodRequestError(f'Choose at most {MAX_DAYS} days.')
    return first.isoformat(), last.isoformat()


def our_water(grid, found, start, progress):
    """Water our model marks on each pass, or None: the check still works with Copernicus alone."""
    try:
        marked = mark_water(grid, found['times'], start, progress)
    except (*NETWORK_ERRORS, ValueError, ModelUnavailable) as exc:
        logging.getLogger(__name__).warning('Our model could not run (%s)', type(exc).__name__)
        return None
    marked[:, found['usual_water'] == UNKNOWN] = UNKNOWN  # A usual river could not be told from a flood here.
    return marked


def fetch_case(collection, start, end, progress=lambda **now: None):
    """progress is told each step as it starts: finding passes, reading map files, then running our model."""
    start, end = check_dates(start, end)
    grid = grid_around(collection)
    needed = np.zeros((grid.height, grid.width), bool)
    for feature in collection['features']:
        rows, cols, mask, _ = field_window(feature, grid.transform, grid.crs, needed.shape)
        needed[rows, cols] |= mask
    if not needed.any():
        raise FloodRequestError('These fields are smaller than one 20 m satellite pixel.')
    with httpx.Client(timeout=60) as client, ThreadPoolExecutor(1) as pool:
        photo = pool.submit(find_photo, client, grid, start, end)
        found = fetch_passes(client, grid, start, end, needed, progress)
        marked = our_water(grid, found, start, progress)
        image, taken = photo.result()
    notices = [f'Contains modified Copernicus Emergency Management Service information {found["times"][-1][:4]} (Global Flood Monitoring).']
    if marked is not None:
        notices.append('Radar for our model: contains modified Copernicus Sentinel data, processed by Microsoft Planetary Computer, CC BY 4.0.')
    if image:
        notices.append(f'Background photo: contains modified Copernicus Sentinel data {taken[:4]}.')
    passes = np.where(found['missing'], NOT_COVERED, found['passes']).astype(np.uint8)
    return {**found, 'passes': passes, 'model': marked, 'title': 'Your fields', 'sample': False, 'fields': collection, 'photo': image, 'photo_date': taken, 'notices': notices}
