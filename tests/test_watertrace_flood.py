"""Field ranking from Copernicus flood passes. Synthetic arrays only; no network."""
import base64
import json
from pathlib import Path
import re

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from scripts import fetch_flood_case as fetcher
from watertrace import flood, main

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


def test_scenes_of_one_pass_are_merged_without_losing_flood():
    a = np.array([[255, 0, 1, 255]], np.uint8)
    b = np.array([[1, 1, 0, 255]], np.uint8)
    assert fetcher.merge_scenes([a, b]).tolist() == [[1, 1, 1, 255]]


def test_items_are_grouped_into_passes_by_time_not_by_scene():
    items = [{'properties': {'datetime': t}} for t in
             ('2025-08-27T13:04:19Z', '2025-08-27T13:03:54Z', '2025-09-04T01:00:01Z', '2025-09-04T00:59:36Z')]
    assert [len(group) for group in fetcher.group_passes(items)] == [2, 2]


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
    assert body['fields'][0]['outline'][0] == pytest.approx([0, 0], abs=.01)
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
    assert 'made-up sample plots' in html
