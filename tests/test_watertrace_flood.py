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
from shapely.geometry import Point, shape

from scripts import fetch_flood_case as fetcher
from watertrace import flood, flood_fetch, main

CRS = 'EPSG:32643'
GRID = from_origin(500000, 3468400, 20, 20)
TIMES = ['2025-08-15T13:04:19Z', '2025-08-27T13:04:19Z', '2025-09-08T13:04:19Z']


def square(name, row, col, size=10):
    """A field whose edges follow pixel edges, so expected counts are exact."""
    return fetcher.field_feature(name, row, col, size, GRID, CRS)


def ranked(passes, *fields):
    collection = {'type': 'FeatureCollection', 'features': list(fields)}
    return flood.rank_fields(np.stack(passes), TIMES[:len(passes)], collection, GRID, CRS)


def blank():
    return np.zeros((60, 60), np.uint8)


def test_excluded_pixels_coded_zero_upstream_become_unknown_not_dry():
    reported = np.array([[0, 0, 1, 0, 255]], np.uint8)
    excluded = np.array([[0, 1, 0, 0, 0]], np.uint8)
    usual = np.array([[0, 0, 0, 2, 0]], np.uint8)
    assert flood.pass_status(reported, excluded, usual).tolist() == [[0, 255, 1, 255, 255]]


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
    assert row['passes'][0] == {'time': TIMES[0], 'state': 'flood', 'flooded_share': 0.2, 'unknown_share': 0.8}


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
    wet = [{'time': TIMES[0], 'state': 'flood', 'flooded_share': 1, 'unknown_share': 0}]
    assert 'up to 4.3 of 155.3 ha' in flood.explain('visit', wet, 4.25, 155.25, False)  # JavaScript rounds halves up.


def test_plots_under_a_hectare_are_given_to_two_decimals():
    wet = [{'time': TIMES[0], 'state': 'flood', 'flooded_share': .5, 'unknown_share': 0}]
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


def test_sample_fields_use_only_eligible_land_and_are_repeatable():
    eligible = np.zeros((120, 100), bool)
    eligible[:, 50:] = True
    one, two = (fetcher.sample_fields(eligible, GRID, CRS) for _ in range(2))
    assert one == two and len(one['features']) > 5
    rows = flood.rank_fields(np.where(eligible, 1, 0).astype(np.uint8)[None], TIMES[:1], one, GRID, CRS)
    assert all(row['peak_flooded_ha'] == row['area_ha'] == 4.0 for row in rows)
    assert all(f['properties']['sample'] is True for f in one['features'])


@pytest.fixture
def case(tmp_path):
    passes = np.zeros((2, 60, 60), np.uint8)
    passes[:, 0:10, 0:10] = 1
    passes[:, 20:30, 20:30] = 255
    fields = {'type': 'FeatureCollection', 'features': [square('Plot 01', 0, 0), square('Plot 02', 20, 20), square('Plot 03', 40, 40)]}
    target = tmp_path / flood.CASE_ID
    fetcher.save_case(target, passes, TIMES[:2], GRID, CRS, fields, np.zeros((120, 120, 3), np.uint8), sources=[])
    return target


def test_saved_case_reloads_exactly(case):
    loaded = flood.load_case(case.parent)
    assert loaded['times'] == TIMES[:2]
    assert loaded['passes'].shape == (2, 60, 60) and (loaded['passes'][:, :10, :10] == 1).all()


def test_existing_case_is_never_overwritten(case):
    before = (case / 'manifest.json').read_bytes()
    with pytest.raises(FileExistsError):
        fetcher.save_case(case, np.zeros((1, 60, 60), np.uint8), TIMES[:1], GRID, CRS,
                          {'type': 'FeatureCollection', 'features': []}, np.zeros((120, 120, 3), np.uint8), sources=[])
    assert (case / 'manifest.json').read_bytes() == before


@pytest.mark.parametrize('name', ['flood.tif', 'fields.geojson', 'photo.jpg'])
def test_changed_or_missing_case_files_are_refused(case, name):
    (case / name).write_bytes((case / name).read_bytes() + b' ')
    with pytest.raises(flood.FloodCaseUnavailable):
        flood.load_case(case.parent)
    (case / name).unlink()
    with pytest.raises(flood.FloodCaseUnavailable):
        flood.load_case(case.parent)


def test_api_explains_how_to_fetch_when_the_case_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'DATA', tmp_path)
    with TestClient(main.app) as client:
        response = client.get('/api/flood')
    assert response.status_code == 503 and 'scripts/fetch_flood_case.py' in response.json()['detail']


def test_api_returns_ranked_fields_layers_and_source_notice(case, monkeypatch):
    monkeypatch.setattr(main, 'DATA', case.parent)
    with TestClient(main.app) as client:
        body = client.get('/api/flood').json()
    assert [f['group'] for f in body['fields']] == ['visit', 'cannot_tell', 'no_flood_seen']
    assert body['size'] == [60, 60] and len(body['images']['passes']) == len(body['times']) == 2
    assert body['fields'][0]['rings'][0][0] == pytest.approx([0, 0], abs=.01)
    assert body['sample'] is True and body['photo_date'] == '2025-09-23'
    assert 30 < body['fields'][0]['lat'] < 32 and 74 < body['fields'][0]['lon'] < 76
    assert any('modified Copernicus Emergency Management Service information' in n for n in body['notices'])
    json.dumps(body, allow_nan=False)


def test_every_unknown_pixel_is_painted_so_zooming_in_never_makes_it_look_dry(case):
    encoded = flood.flood_report(flood.load_case(case.parent))['images']['passes'][0].split(',')[1]
    image = cv2.imdecode(np.frombuffer(base64.b64decode(encoded), np.uint8), cv2.IMREAD_UNCHANGED)
    assert (image[20:30, 20:30, 3] > 0).all()   # unknown
    assert (image[0:10, 0:10, 3] > 0).all()     # flood
    assert (image[40:50, 40:50, 3] == 0).all()  # no flood seen
    assert (image[20, 20] != image[0, 0]).any()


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

    def search(client, bbox, start, end):
        Source.asked.append((bbox, start, end))
        return Source.items
    monkeypatch.setattr(flood_fetch, 'search', search)
    monkeypatch.setattr(flood_fetch, 'read_layer', lambda url, grid, bands=1: Source.layer(url, (grid.height, grid.width)))
    monkeypatch.setattr(flood_fetch, 'find_photo', lambda *args: (None, None))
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


def test_land_outside_a_pass_is_painted_differently_from_land_that_cannot_be_assessed():
    layer = np.array([[flood.CLEAR, flood.FLOOD, flood.UNKNOWN, flood.NOT_COVERED]], np.uint8)
    image = cv2.imdecode(np.frombuffer(base64.b64decode(flood.paint(layer).split(',')[1]), np.uint8), cv2.IMREAD_UNCHANGED)
    assert image[0, 0, 3] == 0 and len({tuple(pixel) for pixel in image[0]}) == 4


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


def test_page_is_reachable_and_keeps_the_strict_content_policy():
    static = Path(main.STATIC)
    with TestClient(main.app) as client:
        page = client.get('/fields')
        home = client.get('/').text
    assert page.status_code == 200 and 'href="/fields"' in home
    html, script = page.text, (static / 'fields.js').read_text()
    assert not re.search(r'\sstyle=|\son\w+=', html)
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)) and set(re.findall(r"\$\('([^']+)'\)", script)) <= set(ids)
    assert 'innerHTML' not in script
    assert 'made-up sample plots' in html + script


def test_page_says_what_leaves_the_computer_and_what_a_satellite_cannot_know():
    static = Path(main.STATIC)
    html = (static / 'fields.html').read_text()
    dialog = html[html.index('id="own-dialog"'):html.index('</dialog>')]
    assert 'stay on this computer' in dialog and 'rough area' in dialog
    assert 'flooded on purpose' in html and 'cannot confirm crop damage' in html
    assert 'accept=".geojson,.json,.kml"' in dialog
    script = (static / 'fields.js').read_text()
    assert 'Sends this location to Google' in html and 'noopener noreferrer' in html + script


def test_both_pages_share_one_navigation_that_marks_the_current_page():
    static = Path(main.STATIC)
    for page, current in (('index.html', '/'), ('fields.html', '/fields')):
        html = (static / page).read_text()
        nav = html[html.index('<nav class="site-nav"'):]
        nav = nav[:nav.index('</nav>')]
        links = re.findall(r'<a href="([^"]+)"( aria-current="page")?', nav)
        assert [link for link, _ in links] == ['/fields', '/']
        assert [link for link, marked in links if marked] == [current]


def test_printed_visit_list_hides_the_screen_layout():
    css = (Path(main.STATIC) / 'style.css').read_text()
    printing = css[css.index('@media print'):]
    assert '#print-sheet' in printing and '.fields-layout' in printing
