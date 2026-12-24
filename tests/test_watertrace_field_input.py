"""Field boundary files as people actually export them. No network."""
import json

import pytest

from watertrace.field_input import FieldInputError, MAX_FIELDS, parse_fields

SQUARE = [[75.10, 31.20], [75.11, 31.20], [75.11, 31.21], [75.10, 31.21], [75.10, 31.20]]


def geojson(*features, **extra):
    return json.dumps({'type': 'FeatureCollection', 'features': list(features), **extra}).encode()


def feature(properties=None, coordinates=None, kind='Polygon', **extra):
    return {'type': 'Feature', 'properties': properties, 'geometry': {'type': kind, 'coordinates': coordinates or [SQUARE]}, **extra}


def shifted(dx):
    return [[[x + dx, y] for x, y in SQUARE]]


def names(result):
    return [f['properties']['id'] for f in result['features']]


def test_names_come_from_common_columns_whatever_their_case():
    result = parse_fields(geojson(feature({'Name': 'North field'}), feature({'FIELD_ID': 17}, shifted(.02)),
                                  feature({'crop': 'rice'}, shifted(.04)), feature(None, shifted(.06), id='A-9')))
    assert names(result) == ['North field', '17', 'Field 3', 'A-9']


def test_repeated_names_stay_distinguishable():
    result = parse_fields(geojson(*(feature({'name': 'Singh'}, shifted(.02 * i)) for i in range(3))))
    assert names(result) == ['Singh', 'Singh (2)', 'Singh (3)']
    result = parse_fields(geojson(*(feature({'name': name}, shifted(.02 * i)) for i, name in enumerate(('A (2)', 'A', 'A')))))
    assert names(result) == ['A (2)', 'A', 'A (3)']


def test_other_columns_and_heights_are_dropped():
    high = [[[x, y, 220.5] for x, y in SQUARE]]
    result = parse_fields(geojson(feature({'name': 'A', 'phone': '555'}, high)))
    assert result['features'][0]['properties'] == {'id': 'A'}
    assert result['features'][0]['geometry']['coordinates'][0][0] == [75.10, 31.20]


def test_kml_from_google_earth_with_a_hole_a_split_field_and_a_marker():
    def ring(dx, size=.01):
        return ' '.join(f'{75.1 + dx + a * size},{31.2 + b * size},0' for a, b in ((0, 0), (1, 0), (1, 1), (0, 1), (0, 0)))
    raw = f'''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder>
<Placemark><name>Pond field</name><Polygon><outerBoundaryIs><LinearRing><coordinates>{ring(0)}</coordinates></LinearRing></outerBoundaryIs>
<innerBoundaryIs><LinearRing><coordinates>75.104,31.204 75.106,31.204 75.106,31.206 75.104,31.206 75.104,31.204</coordinates></LinearRing></innerBoundaryIs></Polygon></Placemark>
<Placemark><name>Split</name><MultiGeometry>{''.join(f'<Polygon><outerBoundaryIs><LinearRing><coordinates>{ring(dx)}</coordinates></LinearRing></outerBoundaryIs></Polygon>' for dx in (.02, .04))}</MultiGeometry></Placemark>
<Placemark><name>Gate</name><Point><coordinates>75.1,31.2,0</coordinates></Point></Placemark>
</Folder></Document></kml>'''.encode()
    result = parse_fields(raw)
    assert names(result) == ['Pond field', 'Split'] and result['skipped'] == 1
    assert [f['geometry']['type'] for f in result['features']] == ['Polygon', 'MultiPolygon']
    assert len(result['features'][0]['geometry']['coordinates']) == 2


@pytest.mark.parametrize('raw,reason', [
    (b'', 'empty'),
    (b'PK\x03\x04rest', 'KMZ'),
    (b'name,lat,lon\nA,31,75', 'GeoJSON or KML'),
    (b'{"type":"FeatureCollection","features":[', 'GeoJSON or KML'),
    (b'{"type":"FeatureCollection","type":"FeatureCollection","features":[]}', 'GeoJSON or KML'),
    (b'<kml><Document></kml>', 'GeoJSON or KML'),
    (b'<!DOCTYPE kml [<!ENTITY a "b">]><kml/>', 'GeoJSON or KML'),
    (geojson(), 'no field outlines'),
    (geojson(feature({}, [75.1, 31.2], 'Point')), 'no field outlines'),
    (geojson(feature({'name': 'Bow'}, [[[75.1, 31.2], [75.11, 31.21], [75.11, 31.2], [75.1, 31.21], [75.1, 31.2]]])), 'Bow'),
    (geojson(feature({'name': 'Metres'}, [[[500000, 3468400], [500200, 3468400], [500200, 3468200], [500000, 3468400]]])), 'longitude and latitude'),
    (geojson(feature(), crs={'type': 'name', 'properties': {'name': 'urn:ogc:def:crs:EPSG::32643'}}), 'longitude and latitude'),
    (geojson(feature({'name': 'A'}), feature({'name': 'B'}, shifted(.6))), '40 km'),
])
def test_files_that_cannot_be_used_say_why(raw, reason):
    with pytest.raises(FieldInputError, match=reason):
        parse_fields(raw)


@pytest.mark.parametrize('name', ['urn:ogc:def:crs:OGC:1.3:CRS84', 'urn:ogc:def:crs:EPSG::4326', 'EPSG:4326'])
def test_qgis_longitude_latitude_declarations_are_accepted(name):
    assert len(parse_fields(geojson(feature(), crs={'type': 'name', 'properties': {'name': name}}))['features']) == 1


def test_too_many_fields_and_too_large_files_are_refused():
    with pytest.raises(FieldInputError, match=str(MAX_FIELDS)):
        parse_fields(geojson(*(feature() for _ in range(MAX_FIELDS + 1))))
    with pytest.raises(FieldInputError, match='2 MB'):
        parse_fields(b' ' * 2_000_001)


def test_a_single_feature_or_bare_polygon_is_enough():
    assert names(parse_fields(json.dumps(feature({'name': 'Solo'})).encode())) == ['Solo']
    assert names(parse_fields(json.dumps({'type': 'Polygon', 'coordinates': [SQUARE]}).encode())) == ['Field 1']
