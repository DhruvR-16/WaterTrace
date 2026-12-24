"""Rank fields to visit from Copernicus Global Flood Monitoring passes. No detection happens here."""
import base64
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import math

from affine import Affine
import cv2
import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform, transform_geom
from shapely.geometry import shape

from watertrace.data_integrity import IntegrityError, cache_path, fingerprint, unique_object
from watertrace.service import png

CASE_ID = 'flood-beas-2025'
TITLE = 'Beas floodplain near Sultanpur Lodhi, Punjab, India'
PHOTO_DATE = '2025-09-23'
FILES = ('flood.tif', 'fields.geojson', 'photo.jpg')
NOTICES = [
    'Contains modified Copernicus Emergency Management Service information 2025 (Global Flood Monitoring).',
    'Background photo and WorldCover: contains modified Copernicus Sentinel data 2025 and 2021.',
    'Sample plots were placed on cropland from ESA WorldCover 2021 v200, © ESA WorldCover project, CC BY 4.0.',
]
CLEAR, FLOOD, NOT_COVERED, UNKNOWN = 0, 1, 254, 255
FLOODED_SHARE = 0.10  # Share of a field that must be flooded before a pass counts.
FLOODED_PIXELS = 3  # One or two wet pixels are often just a field's edge, unless they are half of a tiny field.
UNKNOWN_SHARE = 0.50  # Above this, a pass without flood says nothing about the field.
MIN_PIXELS = 10  # Smaller fields (under 0.4 ha) can show flood but are never called dry.
GROUPS = ('visit', 'cannot_tell', 'no_flood_seen')


class FloodCaseUnavailable(ValueError):
    pass


def pass_status(flood, exclusion, usual_water):
    """Combine the published layers into clear, flood or unknown.

    Copernicus reports 0 both for "no flood" and for land it excludes, so the
    exclusion mask must be applied here. Usual rivers and ponds cannot be judged
    for flooding either.
    """
    for name, layer, codes in (('flood', flood, (0, 1, 255)), ('exclusion', exclusion, (0, 1, 255)),
                               ('usual water', usual_water, (0, 1, 2, 255))):
        if not np.isin(layer, codes).all():
            raise ValueError(f'Unrecognised code in the {name} layer.')
    return np.where((exclusion != 0) | (usual_water != 0), UNKNOWN, flood).astype(np.uint8)


def day(time):
    date = datetime.fromisoformat(time)
    return f'{date.day} {date:%b}'


def hectares(value, area_ha):
    """Many fields are under 0.1 ha, so plots below one hectare get a second decimal."""
    return str(Decimal(value).quantize(Decimal('0.01' if area_ha < 1 else '0.1'), ROUND_HALF_UP))


def nearby(metres, time):
    if metres is None:
        return 'No flood water was mapped in this area, but small patches are often missed.'
    if not metres:
        return f"Mapped flood water reached this field's edge on {day(time)}."
    away = f'{metres} m' if metres < 1000 else f'{metres / 1000:.1f} km'
    return f'Nearest mapped flood water: about {away} away, on {day(time)}.'


def explain(group, passes, peak_ha, area_ha, small, near=(None, None)):
    passes = [p for p in passes if p['state'] != 'not_covered']
    total = len(passes)
    if not total:
        return f'No satellite pass covered this field in this period. {nearby(*near)} Call or visit to find out.'
    if group == 'no_flood_seen':
        return f'No flood water detected on {total} passes. Shallow water and water under crops are often missed.'
    if group == 'cannot_tell' and small:
        return f'This {hectares(area_ha, area_ha)} ha field is too small for a satellite with 20 m pixels to call dry. {nearby(*near)} Call or visit to find out.'
    if group == 'cannot_tell':
        unusable = sum(p['state'] == 'unknown' for p in passes)
        return f'Copernicus could not assess most of this field on {unusable} of {total} passes. {nearby(*near)} Call or visit to find out.'
    wet = [p for p in passes if p['state'] == 'flood']
    hidden_ha = max(wet, key=lambda p: p['flooded_share'])['unknown_share'] * area_ha
    hidden = f' (another {hectares(hidden_ha, area_ha)} ha could not be assessed)' if hidden_ha >= .1 else ''
    text = f'Flood water on {len(wet)} of {total} passes, up to {hectares(peak_ha, area_ha)} of {hectares(area_ha, area_ha)} ha{hidden}. '
    if passes[-1]['state'] == 'flood':
        return text + f"Still there on {day(passes[-1]['time'])}."
    text += f"Last seen on {day(wet[-1]['time'])}"
    return text + ('; the latest pass could not assess this field.' if passes[-1]['state'] == 'unknown' else '.')


def field_window(feature, transform, crs, size):
    """Locate a field on the grid: row and column slices, the pixels inside it, and its outline in pixels."""
    geometry = shape(transform_geom('EPSG:4326', crs, feature['geometry']))
    parts = getattr(geometry, 'geoms', [geometry])
    rings = [[~transform @ point[:2] for point in ring.coords] for part in parts for ring in (part.exterior, *part.interiors)]
    across, down = zip(*(point for ring in rings for point in ring))
    left, top, right, bottom = min(across), min(down), max(across), max(down)
    if min(left, top) < -.01 or right > size[1] + .01 or bottom > size[0] + .01:
        raise ValueError('A field lies outside the mapped area.')
    rows = slice(max(0, math.floor(top)), min(size[0], math.ceil(bottom)))
    cols = slice(max(0, math.floor(left)), min(size[1], math.ceil(right)))
    mask = geometry_mask([geometry], (rows.stop - rows.start, cols.stop - cols.start),
                         transform @ Affine.translation(cols.start, rows.start), invert=True)
    return rows, cols, mask, {'rings': rings, 'area_ha': geometry.area / 10_000, 'inside': geometry.representative_point()}


def nearest_flood(stack, windows, pixel):
    """For each field, the gap in metres to the closest mapped flood on any pass, and that pass.

    Gaps are good to about one pixel. Water beyond the mapped area is not counted.
    """
    nearest = [(None, None)] * len(windows)
    for index, layer in enumerate(stack):
        if not (layer == FLOOD).any():
            continue
        steps = cv2.distanceTransform((layer != FLOOD).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
        for i, (down, across, mask, _) in enumerate(windows):
            around = steps[down, across]
            metres = max(0, float((around[mask] if mask.any() else around).min()) - 1) * pixel  # 1 step: touching.
            unit = 10 if metres < 1000 else 100
            metres = int(metres / unit + .5) * unit
            if nearest[i][0] is None or metres <= nearest[i][0]:
                nearest[i] = metres, index
    return nearest


def rank_fields(stack, times, collection, grid_transform, crs):
    rows = []
    windows = [field_window(feature, grid_transform, crs, stack.shape[1:]) for feature in collection['features']]
    nearest = nearest_flood(stack, windows, grid_transform.a)
    for feature, (down, across, mask, place), (metres, seen) in zip(collection['features'], windows, nearest, strict=True):
        pixels = stack[:, down, across][:, mask]
        if not pixels.size:
            pixels = np.full((len(stack), 1), UNKNOWN, np.uint8)
        small = pixels.shape[1] < MIN_PIXELS
        passes = []
        for time, values in zip(times, pixels, strict=True):
            wet, flooded = int((values == FLOOD).sum()), float((values == FLOOD).mean())
            unseen, unknown = float((values == NOT_COVERED).mean()), float((values >= NOT_COVERED).mean())
            state = ('flood' if flooded >= FLOODED_SHARE and wet >= FLOODED_PIXELS or flooded >= .5
                     else 'not_covered' if unseen > UNKNOWN_SHARE else 'unknown' if small or unknown > UNKNOWN_SHARE else 'clear')
            passes.append({'time': time, 'state': state, 'flooded_share': round(flooded, 4), 'unknown_share': round(unknown, 4)})
        states = [p['state'] for p in passes]
        group = 'visit' if 'flood' in states else 'no_flood_seen' if 'clear' in states and 'unknown' not in states else 'cannot_tell'
        area = round(place['area_ha'], 2)
        peak = round(max(p['flooded_share'] for p in passes) * area, 2)
        (lon,), (lat,) = transform(crs, 'EPSG:4326', [place['inside'].x], [place['inside'].y])
        rows.append({'id': feature['properties']['id'], 'group': group, 'area_ha': area, 'peak_flooded_ha': peak,
                     'passes_flooded': states.count('flood'), 'flood_distance_m': metres if group == 'cannot_tell' else None, 'flood_distance_pass': seen,
                     'reason': explain(group, passes, peak, area, small, (metres, None if seen is None else times[seen])), 'passes': passes, 'lon': round(lon, 5), 'lat': round(lat, 5),
                     'rings': [[[round(x, 2), round(y, 2)] for x, y in ring[:-1]] for ring in place['rings']]})
    rows.sort(key=lambda r: (GROUPS.index(r['group']), -r['passes_flooded'], -r['peak_flooded_ha'],
                             math.inf if r['flood_distance_m'] is None else r['flood_distance_m'], r['id']))
    return [{'rank': i, **row} for i, row in enumerate(rows, 1)]


def load_case(root):
    """Load the fetched case, refusing files that differ from the recorded download."""
    try:
        folder = cache_path(root, CASE_ID)
        manifest = json.loads(cache_path(folder, 'manifest.json').read_bytes(), object_pairs_hook=unique_object)
        for name in FILES:
            if fingerprint(cache_path(folder, name)) != manifest['files'][name]:
                raise IntegrityError(f'{name} changed after it was downloaded.')
        with rasterio.open(folder / 'flood.tif') as source:
            passes, grid_transform, crs = source.read(), source.transform, source.crs
        return {'title': TITLE, 'sample': True, 'photo_date': PHOTO_DATE, 'notices': NOTICES,
                'passes': passes, 'transform': grid_transform, 'crs': crs, 'times': manifest['times'],
                'fields': json.loads((folder / 'fields.geojson').read_bytes()), 'photo': (folder / 'photo.jpg').read_bytes()}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise FloodCaseUnavailable('The flood case is missing or changed. Fetch it with: python scripts/fetch_flood_case.py') from exc


def paint(layer):
    """Fill unknown pixels completely: the page zooms in, where a hatch would leave gaps that look dry."""
    image = np.zeros((*layer.shape, 4), np.uint8)
    image[layer == FLOOD] = (221, 169, 25, 200)  # BGRA blue
    image[layer == UNKNOWN] = (51, 173, 230, 120)  # amber
    image[layer == NOT_COVERED] = (110, 95, 85, 190)  # grey
    return png(image)


def flood_report(case):
    stack, photo = case['passes'], case['photo']
    return {**{key: case[key] for key in ('title', 'sample', 'times', 'photo_date', 'notices')},
            'skipped_items': case['fields'].get('skipped', 0), 'size': [stack.shape[2], stack.shape[1]],
            'fields': rank_fields(stack, case['times'], case['fields'], case['transform'], case['crs']),
            'images': {'photo': photo and 'data:image/jpeg;base64,' + base64.b64encode(photo).decode('ascii'),
                       'passes': [paint(layer) for layer in stack]}}
