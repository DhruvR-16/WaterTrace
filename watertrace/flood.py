"""Rank fields to visit from Copernicus Global Flood Monitoring passes. No detection happens here."""
import base64
from datetime import datetime
import json

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom

from watertrace.data_integrity import IntegrityError, cache_path, fingerprint, unique_object
from watertrace.service import png

CASE_ID = 'flood-beas-2025'
TITLE = 'Beas floodplain near Sultanpur Lodhi, Punjab, India'
FILES = ('flood.tif', 'fields.geojson', 'photo.jpg')
NOTICES = [
    'Contains modified Copernicus Emergency Management Service information 2025 (Global Flood Monitoring).',
    'Background photo and WorldCover: contains modified Copernicus Sentinel data 2025 and 2021.',
    'Sample plots were placed on cropland from ESA WorldCover 2021 v200, © ESA WorldCover project, CC BY 4.0.',
]
CLEAR, FLOOD, UNKNOWN = 0, 1, 255
FLOODED_SHARE = 0.10  # Share of a field that must be flooded before a pass counts.
UNKNOWN_SHARE = 0.50  # Above this, a pass without flood says nothing about the field.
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


def explain(group, passes, peak_ha, area_ha):
    total = len(passes)
    if group == 'no_flood_seen':
        return f'No flood water detected on {total} passes. Water under standing crops can be missed.'
    if group == 'cannot_tell':
        unusable = sum(p['state'] == 'unknown' for p in passes)
        return f'Copernicus could not assess most of this field on {unusable} of {total} passes. Call or visit to find out.'
    wet = [p for p in passes if p['state'] == 'flood']
    hidden_ha = max(wet, key=lambda p: p['flooded_share'])['unknown_share'] * area_ha
    hidden = f' (another {hidden_ha:.1f} ha could not be assessed)' if hidden_ha >= .1 else ''
    text = f'Flood water on {len(wet)} of {total} passes, up to {peak_ha:.1f} of {area_ha:.1f} ha{hidden}. '
    if passes[-1]['state'] == 'flood':
        return text + f"Still there on {day(passes[-1]['time'])}."
    text += f"Last seen on {day(wet[-1]['time'])}"
    return text + ('; the latest pass could not assess this field.' if passes[-1]['state'] == 'unknown' else '.')


def rank_fields(stack, times, collection, transform, crs):
    height, width = stack.shape[1:]
    pixel_ha = abs(transform.a * transform.e) / 10_000
    rows = []
    for feature in collection['features']:
        geometry = transform_geom('EPSG:4326', crs, feature['geometry'])
        outline = [~transform @ tuple(point[:2]) for point in geometry['coordinates'][0]]
        if any(not (-.01 <= x <= width + .01 and -.01 <= y <= height + .01) for x, y in outline):
            raise ValueError('A field lies outside the mapped area.')
        pixels = stack[:, geometry_mask([geometry], (height, width), transform, invert=True)]
        passes = []
        for time, values in zip(times, pixels, strict=True):
            flooded, unknown = float((values == FLOOD).mean()), float((values == UNKNOWN).mean())
            state = 'flood' if flooded >= FLOODED_SHARE else 'unknown' if unknown > UNKNOWN_SHARE else 'clear'
            passes.append({'time': time, 'state': state, 'flooded_share': round(flooded, 4), 'unknown_share': round(unknown, 4)})
        states = [p['state'] for p in passes]
        group = 'visit' if 'flood' in states else 'cannot_tell' if 'unknown' in states else 'no_flood_seen'
        area = round(pixels.shape[1] * pixel_ha, 2)
        peak = round(max(p['flooded_share'] for p in passes) * area, 2)
        corners = np.array(feature['geometry']['coordinates'][0][:-1])
        rows.append({'id': feature['properties']['id'], 'group': group, 'area_ha': area, 'peak_flooded_ha': peak,
                     'passes_flooded': states.count('flood'),
                     'reason': explain(group, passes, peak, area), 'passes': passes,
                     'lon': round(float(corners[:, 0].mean()), 5), 'lat': round(float(corners[:, 1].mean()), 5),
                     'outline': [[round(x, 2), round(y, 2)] for x, y in outline[:-1]]})
    rows.sort(key=lambda r: (GROUPS.index(r['group']), -r['passes_flooded'], -r['peak_flooded_ha'], r['id']))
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
            passes, transform, crs = source.read(), source.transform, source.crs
        return {'passes': passes, 'transform': transform, 'crs': crs, 'times': manifest['times'],
                'fields': json.loads((folder / 'fields.geojson').read_bytes()), 'photo': (folder / 'photo.jpg').read_bytes()}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise FloodCaseUnavailable('The flood case is missing or changed. Fetch it with: python scripts/fetch_flood_case.py') from exc


def paint(layer):
    """Fill unknown pixels completely: the page zooms in, where a hatch would leave gaps that look dry."""
    image = np.zeros((*layer.shape, 4), np.uint8)
    image[layer == FLOOD] = (221, 169, 25, 200)  # BGRA blue
    image[layer == UNKNOWN] = (51, 173, 230, 120)  # amber
    return png(image)


def flood_report(case):
    stack = case['passes']
    return {'title': TITLE, 'times': case['times'], 'notices': NOTICES, 'size': [stack.shape[2], stack.shape[1]],
            'fields': rank_fields(stack, case['times'], case['fields'], case['transform'], case['crs']),
            'images': {'photo': 'data:image/jpeg;base64,' + base64.b64encode(case['photo']).decode('ascii'), 'passes': [paint(layer) for layer in stack]}}
