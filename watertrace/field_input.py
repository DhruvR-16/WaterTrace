"""Read field outlines from GeoJSON or KML. Only a name and an outline are kept for each field."""
import json
import math
from xml.etree import ElementTree

from shapely import force_2d
from shapely.geometry import mapping, shape

from watertrace.zone_input import reject_constant, unique_object

MAX_FIELD_BYTES = 2_000_000
MAX_FIELDS = 300
MAX_SPAN_KM = 40
NAME_COLUMNS = ('name', 'field', 'field_name', 'field_id', 'id', 'title')


class FieldInputError(ValueError):
    pass


def geojson_items(value):
    crs = value.get('crs')
    if crs and not str(crs['properties']['name']).upper().endswith(('CRS84', 'EPSG::4326', 'EPSG:4326')):
        raise FieldInputError('The file uses another map projection. Export it with longitude and latitude (WGS 84, EPSG:4326).')
    features = value['features'] if value['type'] == 'FeatureCollection' else [value]
    for feature in features:
        if feature['type'] != 'Feature':
            feature = {'geometry': feature}
        columns = {str(key).lower(): text for key, text in (feature.get('properties') or {}).items()}
        found = [columns.get(key) for key in NAME_COLUMNS] + [feature.get('id')]
        yield next((str(text) for text in found if text not in (None, '')), ''), feature['geometry']


def kml_ring(node):
    return [[float(number) for number in point.split(',')] for point in node.findtext('{*}LinearRing/{*}coordinates').split()]


def kml_items(text):
    if '<!DOCTYPE' in text.upper():
        raise ValueError('Document type declarations are not accepted.')
    for placemark in ElementTree.fromstring(text).iterfind('.//{*}Placemark'):
        polygons = [[kml_ring(polygon.find('{*}outerBoundaryIs')), *map(kml_ring, polygon.findall('{*}innerBoundaryIs'))]
                    for polygon in placemark.iterfind('.//{*}Polygon')]
        yield placemark.findtext('{*}name') or '', {'type': 'MultiPolygon', 'coordinates': polygons} if polygons else None


def outline(name, geometry):
    """Return a valid flat outline, or None for markers, paths and empty shapes."""
    if not geometry or geometry['type'] not in ('Polygon', 'MultiPolygon'):
        return None
    area = force_2d(shape(geometry))
    if area.is_empty:
        return None
    west, south, east, north = area.bounds
    if not (-180 <= west <= east <= 180 and -80 <= south <= north <= 80):
        raise FieldInputError(f'{name} is not in longitude and latitude. Export the file in WGS 84 (EPSG:4326).')
    if not area.is_valid or not area.area:
        raise FieldInputError(f'The outline of {name} crosses or touches itself. Redraw it and load the file again.')
    return area.geoms[0] if area.geom_type == 'MultiPolygon' and len(area.geoms) == 1 else area


def parse_fields(raw):
    if len(raw) > MAX_FIELD_BYTES:
        raise FieldInputError('The file is larger than 2 MB.')
    if not raw.strip():
        raise FieldInputError('The file is empty.')
    if raw.startswith(b'PK'):
        raise FieldInputError('This looks like a KMZ or zipped file. Save it as KML or GeoJSON instead.')
    try:
        text = raw.decode('utf-8-sig').strip()
        items = list(kml_items(text) if text.startswith('<') else geojson_items(
            json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)))
        if len(items) > MAX_FIELDS:
            raise FieldInputError(f'The file has {len(items)} items. Load up to {MAX_FIELDS} fields at a time.')
        fields, used = [], set()
        for number, (name, geometry) in enumerate(items, 1):
            name = ' '.join(name.split())[:80] or f'Field {number}'
            area = outline(name, geometry)
            if area:
                unique, copy = name, 1
                while unique in used:
                    copy += 1
                    unique = f'{name} ({copy})'
                used.add(unique)
                fields.append((unique, area))
    except FieldInputError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, ElementTree.ParseError):
        raise FieldInputError('The file could not be read. Use GeoJSON or KML with one outline per field.') from None
    if not fields:
        raise FieldInputError('The file has no field outlines. Markers and paths are not enough: draw a shape around each field.')
    edges = list(zip(*(area.bounds for _, area in fields)))
    west, south, east, north = min(edges[0]), min(edges[1]), max(edges[2]), max(edges[3])
    span = 111.32 * max(north - south, (east - west) * math.cos(math.radians((north + south) / 2)))
    if span > MAX_SPAN_KM:
        raise FieldInputError(f'The fields are spread over {span:.0f} km. Load an area up to {MAX_SPAN_KM} km across at a time.')
    # A JSON round trip turns shapely's tuples into plain lists.
    features = [{'type': 'Feature', 'properties': {'id': name}, 'geometry': json.loads(json.dumps(mapping(area)))} for name, area in fields]
    return {'type': 'FeatureCollection', 'features': features, 'skipped': len(items) - len(fields)}
