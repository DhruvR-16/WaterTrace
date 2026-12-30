"""Field ranking from Copernicus flood passes. Synthetic arrays only; no network."""
import base64
import json
from pathlib import Path
import re

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from rasterio.warp import transform_geom
from shapely.geometry import Point, box, shape

from scripts import fetch_flood_case as fetcher
from watertrace import flood, flood_fetch, main

CRS = 'EPSG:32643'
GRID = from_origin(500000, 3468400, 20, 20)
TIMES = ['2025-08-15T13:04:19Z', '2025-08-27T13:04:19Z', '2025-09-08T13:04:19Z']


def square(name, row, col, size=10):
    """A field whose edges follow pixel edges, so expected counts are exact."""
    corners = [GRID @ (col + dx * size, row + dy * size) for dx, dy in ((0, 0), (1, 0), (1, 1), (0, 1), (0, 0))]
    geometry = transform_geom(CRS, 'EPSG:4326', {'type': 'Polygon', 'coordinates': [corners]})
    return {'type': 'Feature', 'properties': {'id': name}, 'geometry': geometry}


def ranked(passes, *fields, marked=None):
    collection = {'type': 'FeatureCollection', 'features': list(fields)}
    return flood.rank_fields(np.stack(passes), TIMES[:len(passes)], collection, GRID, CRS, marked and np.stack(marked))


def blank():
    return np.zeros((60, 60), np.uint8)


def test_excluded_pixels_coded_zero_upstream_become_unknown_not_dry():
    reported = np.array([[0, 0, 1, 0, 255]], np.uint8)
    excluded = np.array([[0, 1, 0, 0, 0]], np.uint8)
    usual = np.array([[0, 0, 0, 2, 0]], np.uint8)
    assert flood.pass_status(reported, excluded, usual).tolist() == [[0, 255, 1, flood.USUAL_WATER, 255]]


def test_the_usual_river_is_not_shown_as_land_the_satellite_cannot_read():
    zero = np.zeros((1, 3), np.uint8)
    status = flood.pass_status(np.array([[1, 0, 0]], np.uint8), np.array([[0, 1, 1]], np.uint8), np.array([[1, 2, 0]], np.uint8))
    assert status.tolist() == [[flood.USUAL_WATER, flood.USUAL_WATER, flood.UNKNOWN]]
    assert (flood.pass_status(zero, zero, zero) == flood.CLEAR).all()


def test_a_field_in_the_usual_river_is_still_never_called_dry():
    river = blank()
    river[0:10, 0:6] = flood.USUAL_WATER
    row = ranked([river, river], square('A', 0, 0))[0]
    assert row['group'] == 'cannot_tell' and row['passes'][0]['unknown_share'] == .6


def test_missing_mask_values_are_unknown():
    zero, missing = np.zeros((1, 1), np.uint8), np.full((1, 1), 255, np.uint8)
    assert flood.pass_status(zero, missing, zero)[0, 0] == flood.UNKNOWN
    assert flood.pass_status(zero, zero, missing)[0, 0] == flood.UNKNOWN


@pytest.mark.parametrize('layer', [0, 1, 2])
def test_unrecognised_upstream_codes_are_refused(layer):
    layers = [np.zeros((2, 2), np.uint8) for _ in range(3)]
    layers[layer][0, 0] = 7
    with pytest.raises(ValueError, match='code'):
        flood.pass_status(*layers)


def test_fields_flooded_on_more_passes_rank_above_larger_but_shorter_flooding():
    first, second = blank(), blank()
    first[0:10, 0:10] = 1                       # A: all of it, once
    first[20:30, 20:25] = second[20:30, 20:25] = 1  # B: half of it, twice
    rows = ranked([first, second], square('A', 0, 0), square('B', 20, 20))
    assert [(r['id'], r['rank'], r['passes_flooded'], r['peak_flooded_ha']) for r in rows] == [
        ('B', 1, 2, 2.0), ('A', 2, 1, 4.0)]


def test_larger_flooded_area_breaks_a_tie_on_passes():
    only = blank()
    only[0:10, 0:3] = 1
    only[20:30, 20:28] = 1
    rows = ranked([only], square('A', 0, 0), square('B', 20, 20))
    assert [r['id'] for r in rows] == ['B', 'A']


def test_unassessable_field_is_listed_between_flooded_and_dry_and_never_called_dry():
    only = blank()
    only[0:10, 0:10] = 1
    only[20:30, 20:30] = 255
    rows = ranked([only], square('dry', 40, 40), square('unseen', 20, 20), square('wet', 0, 0))
    assert [(r['id'], r['group']) for r in rows] == [
        ('wet', 'visit'), ('unseen', 'cannot_tell'), ('dry', 'no_flood_seen')]
    assert 'could not assess' in rows[1]['reason']


def test_one_unusable_pass_is_enough_to_withhold_no_flood_seen():
    hidden = blank()
    hidden[0:10, 0:6] = 255
    assert ranked([blank(), hidden], square('A', 0, 0))[0]['group'] == 'cannot_tell'


def test_flood_evidence_counts_even_when_most_of_the_field_is_unknown():
    only = blank()
    only[0:10, 0:10] = 255
    only[0:10, 0:2] = 1
    row = ranked([only], square('A', 0, 0))[0]
    assert row['group'] == 'visit'
    assert row['passes'][0] == {'time': TIMES[0], 'state': 'flood', 'only_model': False, 'flooded_share': 0.2, 'unknown_share': 0.8}


def test_a_few_flooded_pixels_do_not_send_someone_to_a_field():
    only = blank()
    only[0, 0:9] = 1
    row = ranked([only], square('A', 0, 0))[0]
    assert row['group'] == 'no_flood_seen' and row['passes'][0]['flooded_share'] == 0.09


def test_reason_separates_water_still_present_from_water_last_seen_earlier():
    wet, dry = blank(), blank()
    wet[0:10, 0:10] = 1
    still = ranked([dry, wet, wet], square('A', 0, 0))[0]
    gone = ranked([wet, wet, dry], square('A', 0, 0))[0]
    assert still['reason'] == 'Flood water on 2 of 3 passes, up to 4.0 of 4.0 ha. Still there on 8 Sep.'
    assert gone['reason'] == 'Flood water on 2 of 3 passes, up to 4.0 of 4.0 ha. Last seen on 27 Aug.'


def test_last_seen_is_not_claimed_as_gone_when_the_final_pass_could_not_assess():
    wet, hidden = blank(), blank()
    wet[0:10, 0:10] = 1
    hidden[0:10, 0:10] = 255
    row = ranked([wet, hidden], square('A', 0, 0))[0]
    assert row['reason'].endswith('Last seen on 15 Aug; the latest pass could not assess this field.')


def test_reason_admits_the_part_of_a_flooded_field_that_was_not_assessed():
    only = blank()
    only[0:10, 0:7] = 255
    only[0:10, 7:10] = 1
    assert ranked([only], square('A', 0, 0))[0]['reason'] == (
        'Flood water on 1 of 1 passes, up to 1.2 of 4.0 ha (another 2.8 ha could not be assessed). Still there on 15 Aug.')


def test_field_outside_the_mapped_area_is_refused():
    with pytest.raises(ValueError, match='outside'):
        ranked([blank()], square('A', 55, 55))


def polygon(name, *rings):
    coordinates = [[GRID @ point for point in ring] for ring in rings]
    geometry = transform_geom(CRS, 'EPSG:4326', {'type': 'Polygon', 'coordinates': coordinates})
    return {'type': 'Feature', 'properties': {'id': name}, 'geometry': geometry}


def test_a_tiny_field_under_water_is_a_visit_not_too_small_to_judge():
    """Many Indian fields cover one or two pixels, so they can never reach three flooded ones."""
    one, two = blank(), blank()
    one[0, 0] = 1
    two[0, 0:2] = 1
    assert ranked([one], square('One pixel', 0, 0, size=1))[0]['group'] == 'visit'
    assert ranked([two], square('Half of four', 0, 0, size=2))[0]['group'] == 'visit'
    assert ranked([one], square('Quarter of four', 0, 0, size=2))[0]['group'] == 'cannot_tell'


def test_holes_are_left_out_and_both_edges_reach_the_map():
    only = blank()
    only[4:6, 4:6] = 1  # Water only inside the hole, such as a farm pond.
    row = ranked([only], polygon('A', [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)], [(3, 3), (3, 7), (7, 7), (7, 3), (3, 3)]))[0]
    assert row['group'] == 'no_flood_seen' and row['area_ha'] == 3.36 and len(row['rings']) == 2


def test_directions_point_inside_a_bent_field():
    bent = polygon('L', [(0, 0), (30, 0), (30, 3), (3, 3), (3, 30), (0, 30), (0, 0)])
    row = ranked([blank()], bent)[0]
    assert shape(bent['geometry']).contains(Point(row['lon'], row['lat']))


def test_a_field_with_too_few_pixels_is_never_called_dry():
    row = ranked([blank(), blank()], square('Tiny', 0, 0, size=3))[0]
    assert (row['group'], row['area_ha']) == ('cannot_tell', 0.36)
    assert row['reason'] == 'This 0.36 ha field is too small for a satellite with 20 m pixels to call dry. No flood water was mapped in this area, but small patches are often missed. Call or visit to find out.'


def test_one_or_two_wet_pixels_do_not_flag_a_small_field_but_three_do():
    edge, wet = blank(), blank()
    edge[0, 0:2] = 1
    wet[0, 0:3] = 1
    assert ranked([edge], square('A', 0, 0, size=4))[0]['group'] == 'no_flood_seen'
    assert ranked([wet], square('A', 0, 0, size=4))[0]['group'] == 'visit'


def test_a_sliver_between_pixel_centres_is_unknown_rather_than_an_error():
    row = ranked([blank()], polygon('Sliver', [(0, 0), (9, 0), (9, .2), (0, .2), (0, 0)]))[0]
    assert row['group'] == 'cannot_tell' and row['passes'][0]['unknown_share'] == 1


def test_hectares_in_the_reason_round_the_same_way_as_on_the_page():
    wet = [{'time': TIMES[0], 'state': 'flood', 'only_model': False, 'flooded_share': 1, 'unknown_share': 0}]
    assert 'up to 4.3 of 155.3 ha' in flood.explain('visit', wet, 4.25, 155.25, False)  # JavaScript rounds halves up.


def test_plots_under_a_hectare_are_given_to_two_decimals():
    wet = [{'time': TIMES[0], 'state': 'flood', 'only_model': False, 'flooded_share': .5, 'unknown_share': 0}]
    assert 'up to 0.02 of 0.04 ha' in flood.explain('visit', wet, .02, .04, True)
    assert 'up to 0.5 of 4.0 ha' in flood.explain('visit', wet, .5, 4, False)


def test_fields_that_cannot_be_judged_are_sorted_by_distance_to_flood_water():
    first, second = blank(), blank()
    second[20:30, 50:55] = 1
    rows = ranked([first, second], square('A far', 20, 6, 3), square('B near', 20, 46, 3), square('C dry', 40, 5))
    assert [(r['id'], r['group'], r['flood_distance_m']) for r in rows] == [
        ('B near', 'cannot_tell', 20), ('A far', 'cannot_tell', 820), ('C dry', 'no_flood_seen', None)]
    assert rows[0]['reason'].endswith('Nearest mapped flood water: about 20 m away, on 27 Aug. Call or visit to find out.')


def test_distance_to_flood_water_uses_the_closest_pass_and_never_moves_a_field_out_of_its_group():
    first, second = blank(), blank()
    first[20:30, 30:35] = 1
    second[20:30, 25:27] = 1
    near, flooded = ranked([first, second], square('A', 20, 21, 3), square('B', 20, 30, 4))[::-1]
    assert (near['group'], near['flood_distance_m']) == ('cannot_tell', 20)
    assert 'on 27 Aug' in near['reason'] and near['flood_distance_pass'] == 1
    assert (flooded['id'], flooded['group'], flooded['flood_distance_m']) == ('B', 'visit', None)


def test_flood_water_touching_or_inside_a_field_is_at_no_distance():
    wet = blank()
    wet[20, 20] = 1
    row = ranked([wet], square('A', 20, 20, 3))[0]
    assert (row['group'], row['flood_distance_m']) == ('cannot_tell', 0)
    assert "Mapped flood water reached this field's edge on 15 Aug." in row['reason']


def test_no_mapped_flood_water_is_said_plainly_and_listed_last():
    row = ranked([blank()], square('A', 20, 20, 3))[0]
    assert (row['group'], row['flood_distance_m']) == ('cannot_tell', None)
    assert row['reason'].endswith('No flood water was mapped in this area, but small patches are often missed. Call or visit to find out.')


def test_scenes_of_one_pass_are_merged_without_losing_flood():
    a = np.array([[255, 0, 1, 255]], np.uint8)
    b = np.array([[1, 1, 0, 255]], np.uint8)
    assert flood_fetch.merge_scenes([a, b]).tolist() == [[1, 1, 1, 255]]


def test_items_are_grouped_into_passes_by_time_not_by_scene():
    items = [{'properties': {'datetime': t}} for t in
             ('2025-08-27T13:04:19Z', '2025-08-27T13:03:54Z', '2025-09-04T01:00:01Z', '2025-09-04T00:59:36Z')]
    assert [len(group) for group in flood_fetch.group_passes(items)] == [2, 2]


def downloaded(passes, fields):
    return {'passes': passes, 'model': np.zeros_like(passes), 'times': TIMES[:len(passes)], 'transform': GRID, 'crs': CRS, 'fields': fields,
            'photo': b'jpeg', 'photo_date': '2025-09-23', 'sources': []}


@pytest.fixture
def case(tmp_path):
    passes = np.zeros((2, 60, 60), np.uint8)
    passes[:, 0:10, 0:10] = 1
    passes[:, 20:30, 20:30] = 255
    fields = {'type': 'FeatureCollection', 'features': [square('Plot 01', 0, 0), square('Plot 02', 20, 20), square('Plot 03', 40, 40)]}
    target = tmp_path / flood.CASE_ID
    fetcher.save_case(target, downloaded(passes, fields))
    return target


def test_saved_case_reloads_exactly(case):
    loaded = flood.load_case(case.parent)
    assert loaded['times'] == TIMES[:2]
    assert loaded['passes'].shape == (2, 60, 60) and (loaded['passes'][:, :10, :10] == 1).all()


def test_existing_case_is_never_overwritten(case):
    before = (case / 'manifest.json').read_bytes()
    with pytest.raises(FileExistsError):
        fetcher.save_case(case, downloaded(np.zeros((1, 60, 60), np.uint8), {'type': 'FeatureCollection', 'features': []}))
    assert (case / 'manifest.json').read_bytes() == before


@pytest.mark.parametrize('name', ['flood.tif', 'model.tif', 'fields.geojson', 'photo.jpg'])
def test_changed_or_missing_case_files_are_refused(case, name):
    (case / name).write_bytes((case / name).read_bytes() + b' ')
    with pytest.raises(flood.FloodCaseUnavailable):
        flood.load_case(case.parent)
    (case / name).unlink()
    with pytest.raises(flood.FloodCaseUnavailable):
        flood.load_case(case.parent)


def test_example_flood_ships_with_the_app():
    with TestClient(main.app) as client:
        response = client.get('/api/flood')
    assert response.status_code == 200
    assert (len(response.json()['fields']), len(response.json()['times'])) == (15, 5)


def test_api_says_when_the_example_is_damaged(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'EXAMPLE', tmp_path)
    with TestClient(main.app) as client:
        response = client.get('/api/flood')
    assert response.status_code == 503 and 'git checkout' in response.json()['detail']


def test_api_returns_ranked_fields_layers_and_source_notice(case, monkeypatch):
    monkeypatch.setattr(main, 'EXAMPLE', case.parent)
    with TestClient(main.app) as client:
        body = client.get('/api/flood').json()
    assert [f['group'] for f in body['fields']] == ['visit', 'cannot_tell', 'no_flood_seen']
    assert body['size'] == [60, 60] and len(body['images']['flood']) == len(body['images']['unknown']) == len(body['times']) == 2
    assert body['fields'][0]['rings'][0][0] == pytest.approx([0, 0], abs=.01)
    assert body['sample'] is True and body['photo_date'] == '2025-09-23'
    assert 30 < body['fields'][0]['lat'] < 32 and 74 < body['fields'][0]['lon'] < 76
    assert any('modified Copernicus Emergency Management Service information' in n for n in body['notices'])
    json.dumps(body, allow_nan=False)


def test_every_pixel_the_satellite_cannot_judge_is_marked_on_the_map(case):
    images = flood.flood_report(flood.load_case(case.parent))['images']
    water, unknown = decoded(images['flood'][0]), decoded(images['unknown'][0])
    detail = water.shape[0] // 60
    assert (unknown[20:30, 20:30, 3] > 0).all() and (unknown[40:50, 40:50, 3] == 0).all()
    assert (water[0:9 * detail, 0:9 * detail, 3] > 0).all() and (water[40 * detail:50 * detail, 40 * detail:50 * detail, 3] == 0).all()


def decoded(address):
    return cv2.imdecode(np.frombuffer(base64.b64decode(address.split(',')[1]), np.uint8), cv2.IMREAD_UNCHANGED)


def test_water_on_the_map_has_a_shoreline_and_no_small_patch_disappears():
    layer = blank()
    layer[10:40, 10:40] = flood.FLOOD
    layer[50, 50] = flood.FLOOD
    image = decoded(flood.paint_flood(layer))
    detail = image.shape[0] // 60
    assert detail >= 2 and image.shape[1] == 60 * detail
    seen = image[..., 3].reshape(60, detail, 60, detail).max((1, 3)) > 0
    assert seen[10:40, 10:40].all() and seen[50, 50]
    assert not seen[:9].any() and not seen[42:49].any()
    middle, shore = image[25 * detail, 25 * detail], image[25 * detail, 10 * detail:12 * detail]
    assert (shore[..., :3].max(0) > middle[:3]).all()  # Lighter than the water.


def test_land_a_pass_missed_is_dimmed_and_land_it_cannot_read_has_its_own_layer():
    layer = blank()
    layer[:, :20], layer[:, 20:30], layer[:, 30:40] = flood.NOT_COVERED, flood.UNKNOWN, flood.USUAL_WATER
    water, unknown = decoded(flood.paint_flood(layer)), decoded(flood.paint_unknown(layer))
    detail = water.shape[0] // 60
    assert (water[:, :19 * detail, 3] > 0).all() and (water[:, 21 * detail:, 3] == 0).all()
    assert ((unknown[..., 3] > 0) == (layer == flood.UNKNOWN)).all()


def test_report_gives_the_flooded_area_and_how_much_each_pass_saw(case):
    data = flood.load_case(case.parent)
    data['passes'][1, :, 30:] = flood.NOT_COVERED
    report = flood.flood_report(data)
    assert report['area_km2'] == 1.44  # 60 x 60 pixels of 20 m.
    assert report['flooded_km2'] == [.04, .04] and report['covered_share'] == [1, .5]
    assert len(report['images']['flood']) == len(report['images']['unknown']) == 2


def test_passes_are_dated_in_indian_time_everywhere(case):
    """A pass at 23:50 UTC is the next morning in India."""
    data = {**flood.load_case(case.parent), 'times': ['2025-08-15T13:04:19Z', '2025-08-27T23:50:00Z']}
    report = flood.flood_report(data)
    assert report['times'] == ['2025-08-15T18:34:19+05:30', '2025-08-28T05:20:00+05:30']
    assert report['fields'][0]['passes'][1]['time'] == report['times'][1]
    assert report['fields'][0]['reason'].endswith('Still there on 28 Aug.')


# --- Any place, any dates: a fake catalog and fake downloads stand in for the network. ---

def scene(time, tile='T3', host='https://data.eodc.eu/'):
    assets = {name: {'href': f'{host}{name}-{time[:10]}-{tile}.tif'} for name in ('ensemble_flood_extent', 'exclusion_mask')}
    assets['reference_water_mask'] = {'href': f'{host}reference_water_mask-{tile}.tif'}
    return {'id': f'{time}-{tile}', 'properties': {'datetime': time}, 'assets': assets}


@pytest.fixture
def copernicus(monkeypatch):
    """items: catalog answer. layer(url, shape): the array behind one address."""
    class Source:
        items, layer, asked = [scene(t) for t in TIMES], staticmethod(lambda url, shape: np.zeros(shape, np.uint8)), []
        ours = staticmethod(lambda shape: np.zeros(shape, np.uint8))

    def search(client, bbox, start, end):
        Source.asked.append((bbox, start, end))
        return Source.items
    monkeypatch.setattr(flood_fetch, 'search', search)
    monkeypatch.setattr(flood_fetch, 'read_layer', lambda url, grid, bands=1: Source.layer(url, (grid.height, grid.width)))
    monkeypatch.setattr(flood_fetch, 'find_photo', lambda *args: (None, None))
    monkeypatch.setattr(flood_fetch, 'mark_water', lambda grid, times, start, progress: Source.ours((len(times), grid.height, grid.width)))
    return Source


def own_fields(*fields):
    return {'type': 'FeatureCollection', 'features': list(fields), 'skipped': 0}


def test_own_fields_are_ranked_on_the_passes_found_for_their_dates(copernicus):
    copernicus.layer = lambda url, shape: np.full(shape, int('flood_extent-2025-08-27' in url), np.uint8)
    report = flood.flood_report(flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10'))
    assert report['sample'] is False and report['photo_date'] is None and report['images']['photo'] is None
    assert [p['state'] for p in report['fields'][0]['passes']] == ['clear', 'flood', 'clear']
    assert copernicus.asked[0][1:] == ('2025-08-10', '2025-09-10')


def test_only_a_padded_area_is_sent_never_the_exact_field_edges(copernicus):
    field = square('Mine', 0, 0)
    flood_fetch.fetch_case(own_fields(field), '2025-08-10', '2025-09-10')
    asked, exact = copernicus.asked[0][0], shape(field['geometry']).bounds
    assert all(abs(a - b) > .01 for a, b in zip(asked, exact))


def half_covered(flooded_on):
    """The 27 August pass sees only the eastern half of the area, and it is under water there."""
    def layer(url, shape):
        data = np.zeros(shape, np.uint8)
        if 'flood_extent-2025-08-27' in url:
            data[:, :shape[1] // 2], data[:, shape[1] // 2:] = 255, flooded_on
        return data
    return layer


def test_flood_seen_by_a_pass_that_missed_other_fields_still_sends_someone(copernicus):
    copernicus.layer = half_covered(1)
    fields = own_fields(square('West', 0, 0), square('East', 0, 45))
    rows = flood.flood_report(flood_fetch.fetch_case(fields, '2025-08-10', '2025-09-10'))['fields']
    assert [(r['id'], r['group']) for r in rows] == [('East', 'visit'), ('West', 'no_flood_seen')]
    assert [p['state'] for p in rows[1]['passes']] == ['clear', 'not_covered', 'clear']
    assert rows[0]['reason'].startswith('Flood water on 1 of 3 passes')
    assert rows[1]['reason'].startswith('No flood water detected on 2 passes')


def test_a_field_no_pass_covered_is_never_called_dry(copernicus):
    copernicus.items = [scene(TIMES[1])]
    copernicus.layer = half_covered(0)
    fields = own_fields(square('West', 0, 0), square('East', 0, 45))
    rows = {r['id']: r for r in flood.flood_report(flood_fetch.fetch_case(fields, '2025-08-10', '2025-09-10'))['fields']}
    assert rows['West']['group'] == 'cannot_tell'
    assert rows['West']['reason'] == (
        'No satellite pass covered this field in this period. No flood water was mapped in this area, but small patches are often missed. Call or visit to find out.')


def test_a_record_published_without_its_mask_shows_flood_but_never_dry(copernicus):
    """Copernicus published 16 September 2025 over Punjab without the exclusion mask."""
    copernicus.items = [scene(TIMES[0]), scene(TIMES[1]), scene(TIMES[2])]
    del copernicus.items[1]['assets']['exclusion_mask']

    def layer(url, shape):
        data = np.zeros(shape, np.uint8)
        data[:, shape[1] // 2:] = 'flood_extent-2025-08-27' in url
        return data
    copernicus.layer = layer
    case = flood_fetch.fetch_case(own_fields(square('West', 0, 0), square('East', 0, 45)), '2025-08-10', '2025-09-10')
    rows = {r['id']: r for r in flood.flood_report(case)['fields']}
    assert rows['East']['group'] == 'visit'
    assert [p['state'] for p in rows['West']['passes']] == ['clear', 'unknown', 'clear']
    assert 'exclusion_mask' not in case['sources'][1]['items'][0]


def test_a_pass_that_never_saw_the_fields_is_not_listed(copernicus):
    copernicus.layer = lambda url, shape: np.full(shape, 255 if 'flood_extent-2025-08-27' in url else 0, np.uint8)
    case = flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10')
    assert case['times'] == [TIMES[0], TIMES[2]]


def test_usual_water_is_read_from_every_map_tile_the_fields_touch(copernicus):
    copernicus.items = [scene(TIMES[0], 'west'), scene(TIMES[0], 'east')]
    def layer(url, shape):
        data = np.zeros(shape, np.uint8)
        if 'reference_water' in url:
            data[:] = 255 if 'west' in url else 1
        return data
    copernicus.layer = layer
    case = flood_fetch.fetch_case(own_fields(square('Lake', 0, 0)), '2025-08-10', '2025-09-10')
    assert flood.flood_report(case)['fields'][0]['group'] == 'cannot_tell'


@pytest.mark.parametrize('start,end,reason', [
    ('2025-09-10', '2025-08-10', 'before'), ('2014-08-10', '2014-09-10', '2015'), ('2999-01-01', '2999-01-05', 'future'),
    ('2025-01-01', '2025-06-01', '60 days'), ('last week', '2025-09-10', 'date'), ('', '', 'date')])
def test_unusable_dates_are_explained_before_anything_is_downloaded(copernicus, start, end, reason):
    with pytest.raises(flood_fetch.FloodRequestError, match=reason):
        flood_fetch.fetch_case(own_fields(square('A', 0, 0)), start, end)
    assert not copernicus.asked


def test_no_pass_and_no_complete_pass_are_reported_not_ranked(copernicus):
    copernicus.layer = lambda url, shape: np.full(shape, 255, np.uint8)
    with pytest.raises(flood_fetch.FloodRequestError, match='covered these fields'):
        flood_fetch.fetch_case(own_fields(square('A', 0, 0)), '2025-08-10', '2025-09-10')
    copernicus.items = []
    with pytest.raises(flood_fetch.FloodRequestError, match='no satellite pass'):
        flood_fetch.fetch_case(own_fields(square('A', 0, 0)), '2025-08-10', '2025-09-10')


def test_a_catalog_answer_cannot_redirect_downloads_to_another_host(copernicus):
    copernicus.items = [scene(TIMES[0], host='https://data.eodc.eu.example/')]
    with pytest.raises(OSError, match='host'):
        flood_fetch.fetch_case(own_fields(square('A', 0, 0)), '2025-08-10', '2025-09-10')


def post_fields(client, content, **form):
    return client.post('/api/flood', data={'start': '2025-08-10', 'end': '2025-09-10', **form}, files={'fields': ('f.geojson', content)})


def test_api_ranks_an_uploaded_file_and_mentions_items_it_left_out(copernicus):
    marker = {'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Point', 'coordinates': [75.0, 31.3]}}
    content = json.dumps({'type': 'FeatureCollection', 'features': [square('Mine', 0, 0), marker]})
    with TestClient(main.app) as client:
        response = post_fields(client, content)
    body = response.json()
    assert response.status_code == 200 and [f['id'] for f in body['fields']] == ['Mine'] and body['skipped_items'] == 1


def test_api_separates_bad_files_bad_dates_and_an_unreachable_service(copernicus, monkeypatch):
    good = json.dumps(own_fields(square('Mine', 0, 0)))
    def unreachable(*args):
        raise httpx.ConnectError('secret internal detail')
    with TestClient(main.app) as client:
        assert post_fields(client, 'nonsense').status_code == 422
        assert post_fields(client, good, end='2025-08-01').status_code == 422
        assert post_fields(client, good, extra='x').status_code in (400, 422)
        assert client.post('/api/flood', data={'start': '2025-08-10', 'end': '2025-09-10'}, files={}).status_code in (415, 422)
        monkeypatch.setattr(flood_fetch, 'search', unreachable)
        failed = post_fields(client, good)
    assert failed.status_code == 502 and 'secret' not in failed.text and 'Copernicus' in failed.json()['detail']


def test_each_real_step_is_reported_while_the_maps_are_fetched(copernicus):
    steps = []
    flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10', progress=lambda **now: steps.append(now))
    assert steps[:2] == [{'step': 'search'}, {'step': 'maps', 'passes': 3, 'files': 0, 'total': 7}]
    assert steps[-1] == {'step': 'maps', 'passes': 3, 'files': 7, 'total': 7}  # Three floods, three masks, one usual-water map.


def test_a_running_check_can_be_followed_and_is_forgotten_when_it_ends(copernicus, monkeypatch):
    run, seen = '0b1c7e9a-5d1f-4c55-9d0e-1a2b3c4d5e6f', []
    def layer(url, shape):
        seen.append(dict(main.RUNS))
        return np.zeros(shape, np.uint8)
    copernicus.layer = layer
    good = json.dumps(own_fields(square('Mine', 0, 0)))
    with TestClient(main.app) as client:
        for header in (run, 'not a run id'):
            done = client.post('/api/flood', data={'start': '2025-08-10', 'end': '2025-09-10'}, files={'fields': ('f.geojson', good)}, headers={'X-WaterTrace-Run': header})
            assert done.status_code == 200
        assert client.get(f'/api/flood/progress/{run}').json() == {}
        monkeypatch.setitem(main.RUNS, run, {'step': 'maps', 'passes': 3, 'files': 2})
        assert client.get(f'/api/flood/progress/{run}').json() == {'step': 'maps', 'passes': 3, 'files': 2}
    assert seen[0][run]['step'] == 'maps' and seen[0][run]['fields'] == 1 and seen[-1] == {}


def test_the_example_is_real_fields_ranked_the_same_way_as_your_own(copernicus, tmp_path, monkeypatch):
    monkeypatch.setattr(fetcher, 'EXAMPLES', tmp_path)
    monkeypatch.setattr(flood_fetch, 'find_photo', lambda *args: (b'jpeg', '2021-09-10'))
    copernicus.layer = lambda url, shape: np.full(shape, int('flood_extent-2025-08-27' in url), np.uint8)
    fetcher.main()
    report = flood.flood_report(flood.load_case(tmp_path))
    assert copernicus.asked[-1][1:] == ('2021-08-05', '2021-09-05')
    assert len(report['fields']) == 15 and {f['group'] for f in report['fields']} == {'visit'}
    assert report['sample'] is True and report['photo_date'] == '2021-09-10' and 'Bihar' in report['title']
    assert any('Wang et al. 2022' in n and 'CC BY 4.0' in n for n in report['notices'])


def test_an_example_without_its_photo_is_not_saved(copernicus, tmp_path, monkeypatch):
    monkeypatch.setattr(fetcher, 'EXAMPLES', tmp_path)
    with pytest.raises(OSError, match='photo'):
        fetcher.main()
    assert not list(tmp_path.iterdir())


def test_the_field_page_is_home_and_the_radar_tool_has_its_own_address():
    with TestClient(main.app) as client:
        home, old, radar = (client.get(path) for path in ('/', '/fields', '/radar'))
        example = client.get('/static/example-fields.geojson')
    assert home.status_code == old.status_code == radar.status_code == example.status_code == 200
    assert home.text == old.text and 'id="check-form"' in home.text and 'href="/radar"' in home.text
    assert 'id="getting-started"' in radar.text


# --- The dashboard ---

def dashboard(name):
    return (Path(main.STATIC) / f'dashboard.{name}').read_text()


def shared():
    return (Path(main.STATIC) / 'base.css').read_text()


def test_the_dashboard_keeps_the_strict_content_policy_and_every_control_exists():
    with TestClient(main.app) as client:
        html = client.get('/').text
    script, drawing = dashboard('js'), (Path(main.STATIC) / 'map.js').read_text()
    assert html == dashboard('html') and not re.search(r'\sstyle=|\son\w+=', html)
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)) and set(re.findall(r"\$\('([^']+)'\)", script)) <= set(ids)
    assert 'innerHTML' not in script + drawing
    assert set(re.findall(r'href="#(i-[^"]+)"', html)) <= set(ids)


def test_the_dashboard_says_what_a_satellite_cannot_know_without_a_click():
    html = dashboard('html')
    always = html[html.index('class="foot"'):html.index('<details>')]
    assert 'does not mean dry' in always and 'cannot confirm crop damage' in always
    assert 'Sends this location to Google' in html and 'rel="noopener noreferrer"' in html


def test_every_feature_can_be_reached_from_the_top_bar():
    header = dashboard('html').split('<header>')[1].split('</header>')[0]
    words = re.sub(r'\s+', ' ', re.sub('<[^>]+>', ' ', header))
    assert all(name in words for name in ('Fields', 'Radar images', 'Accuracy', 'Help', 'Export', 'New check', 'Print visit list', 'Download for Excel'))
    phone = shared().split('@media (max-width:600px)')[1]
    assert 'id="menu-button"' in header and '#menu-button { display:inline-flex' in phone  # Hidden links stay one tap away.


def test_the_dashboard_uses_small_but_readable_type():
    sizes = [float(size) for size in re.findall(r'(?:font-size|font):[^;}]*?(\d+(?:\.\d+)?)px', shared() + dashboard('css'))]
    assert len(sizes) > 12 and min(sizes) >= 12 and sorted(sizes)[-2] <= 22 and max(sizes) <= 26


def test_the_check_panel_says_what_leaves_the_computer():
    html, script = dashboard('html'), dashboard('js')
    form = html[html.index('id="check"'):html.index('<dialog')]
    assert 'stay on this computer' in form and 'rough area' in form
    assert 'accept=".geojson,.json,.kml"' in form
    assert all(f'id="{name}"' in form for name in ('file', 'use-example', 'when-live', 'when-past', 'start', 'end', 'run', 'stop'))
    assert 'flooded for rice' in html and 'innerHTML' not in script


def test_the_accuracy_page_gives_the_weak_numbers_with_the_strong_ones():
    html = dashboard('html')
    page = html[html.index('id="accuracy"'):html.index('</dialog>', html.index('id="accuracy"'))]
    assert all(number in page for number in ('98.7%', '59%', '70%', 'under 10%', '14%', '1%'))
    assert 'No farmer or field visit has confirmed' in page


def test_the_printed_visit_list_hides_the_screen_layout():
    printing = dashboard('css').split('@media print')[1]
    assert 'body > :not(#print-sheet) { display:none!important; }' in printing


def test_a_small_farm_still_gets_a_map_that_fills_the_screen():
    def size(*fields):
        grid = flood_fetch.grid_around(own_fields(*fields))
        return grid.width * flood_fetch.PIXEL, grid.height * flood_fetch.PIXEL
    width, height = size(square('Mine', 0, 0))
    assert 24_000 <= width <= 24_400 and 15_000 <= height <= 15_400
    far = square('Far', 0, 0)
    far['geometry']['coordinates'] = [[[x + .5, y] for x, y in ring] for ring in far['geometry']['coordinates']]
    assert size(square('Mine', 0, 0), far)[0] > 45_000  # Never cuts off fields that are far apart.


def photo_tile(day, clouds, west, east, host=flood_fetch.PHOTO_HOST):
    return {'geometry': {'type': 'Polygon', 'coordinates': [[[west, 0], [east, 0], [east, 1], [west, 1], [west, 0]]]},
            'properties': {'datetime': f'{day}T05:00:00Z', 'eo:cloud_cover': clouds}, 'assets': {'visual': {'href': f'{host}{day}-{west}.tif'}}}


def test_photo_tiles_of_one_day_are_joined_and_full_views_come_first():
    tiles = [photo_tile('2025-09-01', 0, 0, .4), photo_tile('2025-09-05', 20, 0, .6), photo_tile('2025-09-05', 10, .5, 1),
             photo_tile('2025-09-09', 5, 0, 1), photo_tile('2025-09-10', 0, 0, 1, 'https://elsewhere.example/')]
    days = flood_fetch.photo_days(tiles, box(0, 0, 1, 1))
    assert [(day, len(items)) for day, items in days] == [('2025-09-09', 1), ('2025-09-05', 2), ('2025-09-01', 1)]


@pytest.mark.parametrize('ink', ['ink', 'soft', 'mute', 'faint', 'visit', 'call', 'clear', 'water'])
def test_text_colours_on_the_dark_panels_have_readable_contrast(ink):
    colours = dict(re.findall(r'--(\w+):#([0-9a-f]{6})', shared()))
    def luminance(colour):
        parts = [int(colour[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        return sum(weight * (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4) for c, weight in zip(parts, (.2126, .7152, .0722)))
    assert (luminance(colours[ink]) + .05) / (luminance(colours['panel']) + .05) >= 4.5


# --- Our own model beside Copernicus ---

def test_water_only_our_model_saw_sends_someone_and_says_so():
    ours = blank()
    ours[0:10, 0:4] = 1
    row = ranked([blank(), blank()], square('A', 0, 0), marked=[blank(), ours])[0]
    assert row['group'] == 'visit' and [p['only_model'] for p in row['passes']] == [False, True]
    assert row['reason'] == 'Flood water on 1 of 2 passes, up to 1.6 of 4.0 ha. Only our model marked it, not Copernicus. Still there on 27 Aug.'


def test_a_field_both_maps_show_under_water_is_not_credited_to_our_model():
    theirs, ours = blank(), blank()
    theirs[0:10, 0:3], ours[0:10, 0:6] = 1, 1
    row = ranked([theirs, blank()], square('A', 0, 0), marked=[ours, ours])[0]
    assert [p['only_model'] for p in row['passes']] == [False, True] and row['passes'][0]['flooded_share'] == .6
    assert 'On 1 of them only our model marked it' in row['reason']


def test_our_model_never_calls_a_field_dry():
    hidden = np.full((60, 60), flood.UNKNOWN, np.uint8)
    row = ranked([hidden], square('A', 0, 0), marked=[blank()])[0]  # It read the land and marked nothing.
    assert row['group'] == 'cannot_tell'


def test_our_model_cannot_turn_a_usual_river_or_missed_land_into_flood():
    passes = np.array([[flood.USUAL_WATER, flood.NOT_COVERED, flood.UNKNOWN, flood.CLEAR, flood.FLOOD]], np.uint8)
    assert flood.add_our_water(passes, np.ones_like(passes)).tolist() == [[flood.USUAL_WATER, flood.NOT_COVERED, 1, 1, 1]]
    assert flood.add_our_water(passes, np.zeros_like(passes)).tolist() == passes.tolist()


def test_water_only_our_model_saw_has_its_own_colour_and_area():
    theirs, ours = blank(), blank()
    theirs[10:30, 10:20], ours[10:30, 10:30] = 1, 1
    stack = flood.add_our_water(theirs, ours)
    image = decoded(flood.paint_flood(stack, (stack == 1) & (theirs != 1)))
    detail = image.shape[0] // 60
    both, mine = image[20 * detail, 15 * detail], image[20 * detail, 25 * detail]
    assert both.tolist() == [214, 150, 52, 150] and mine.tolist() == [246, 108, 160, 170]


def test_a_check_uses_our_model_and_still_works_without_it(copernicus, monkeypatch):
    copernicus.ours = lambda shape: np.ones(shape, np.uint8)
    report = flood.flood_report(flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10'))
    assert report['fields'][0]['group'] == 'visit' and report['model_ran'] == [True] * 3 and report['only_model_km2'][0] > 0
    assert any('Planetary Computer' in text for text in report['notices'])

    def unreachable(*args):
        raise httpx.ConnectError('down')
    monkeypatch.setattr(flood_fetch, 'mark_water', unreachable)
    report = flood.flood_report(flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10'))
    assert report['fields'][0]['group'] == 'no_flood_seen' and report['model_ran'] == [False] * 3
    assert not any('Planetary Computer' in text for text in report['notices'])


def test_our_model_is_ignored_where_the_usual_rivers_are_not_known(copernicus):
    copernicus.layer = lambda url, shape: np.full(shape, 255 if 'reference_water' in url else 0, np.uint8)
    copernicus.ours = lambda shape: np.ones(shape, np.uint8)
    assert flood.flood_report(flood_fetch.fetch_case(own_fields(square('Mine', 0, 0)), '2025-08-10', '2025-09-10'))['fields'][0]['group'] == 'cannot_tell'
