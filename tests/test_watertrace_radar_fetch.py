"""Which radar images our model reads for a Copernicus pass. A fake catalog stands in for the network."""
import numpy as np
import pytest

from watertrace import flood_model, radar_fetch
from watertrace.flood_fetch import grid_from_edges

GRID = grid_from_edges(500000, 2800000, 501000, 2800800, 'EPSG:32645')


def scene(time, track, host=radar_fetch.RADAR_HOST, west=80):
    outline = {'type': 'Polygon', 'coordinates': [[[west, 20], [95, 20], [95, 30], [west, 30], [west, 20]]]}
    return {'collection': 'sentinel-1-rtc', 'geometry': outline, 'properties': {'datetime': time, 'sat:relative_orbit': track},
            'assets': {band: {'href': f'{host}{time}-{band}.tif'} for band in ('vv', 'vh')}}


@pytest.fixture
def radar(monkeypatch):
    class Source:
        during, dry, pairs, asked = [], [], [], []

    def search(self, collection, bounds, start, end, query=None):
        Source.asked.append((str(start), str(end)))
        return Source.dry if str(start).endswith('-03-01') else Source.during

    def water_map(during, before):
        Source.pairs.append((round(float(during[0, 0, 0])), round(float(before[0, 0, 0]))))
        return np.ones(during.shape[1:], np.uint8)
    # Brightness stands for the day of the month, so a pair of images can be recognised.
    monkeypatch.setattr(radar_fetch.Catalog, 'search', search)
    monkeypatch.setattr(radar_fetch.Catalog, 'read', lambda self, item, asset, grid, **options: np.full((grid.height, grid.width), 10 ** (int(item['properties']['datetime'][8:10]) / 10)))
    monkeypatch.setattr(flood_model, 'load_model', lambda: None)
    monkeypatch.setattr(flood_model, 'water_map', water_map)
    return Source


def mark(*times, start='2025-08-01'):
    return radar_fetch.mark_water(GRID, list(times), start, lambda **now: None)


def test_each_pass_is_paired_with_the_last_dry_image_of_the_same_track(radar):
    radar.during = [scene('2025-08-07T00:20:01Z', 19), scene('2025-08-16T12:29:50Z', 158)]
    radar.dry = [scene('2025-05-03T00:20:00Z', 19), scene('2025-05-15T00:20:00Z', 19), scene('2025-05-22T12:30:00Z', 158)]
    marked = mark('2025-08-07T00:19:54Z', '2025-08-16T12:29:44Z')
    assert sorted(radar.pairs) == [(7, 15), (16, 22)] and (marked == 1).all()


def test_a_dry_image_that_misses_part_of_the_area_is_not_preferred(radar):
    radar.during = [scene('2025-08-07T00:20:01Z', 19)]
    radar.dry = [scene('2025-05-03T00:20:00Z', 19), scene('2025-05-15T00:20:00Z', 19, west=94)]
    mark('2025-08-07T00:19:54Z')
    assert radar.pairs == [(7, 3)]


def test_a_pass_without_a_usable_pair_stays_unknown(radar):
    radar.during = [scene('2025-08-07T00:20:01Z', 19), scene('2025-08-16T12:29:50Z', 158)]
    radar.dry = [scene('2025-05-15T00:20:00Z', 19)]
    marked = mark('2025-08-07T00:19:54Z', '2025-08-11T12:21:00Z', '2025-08-16T12:29:44Z')
    assert [(layer == flood_model.UNKNOWN).all() for layer in marked] == [False, True, True]


@pytest.mark.parametrize('start,year', [('2025-08-10', 2025), ('2025-06-01', 2025), ('2025-05-20', 2024), ('2026-01-05', 2025)])
def test_the_dry_season_is_over_before_the_check_begins(start, year):
    assert radar_fetch.dry_season(start) == (f'{year}-03-01', f'{year}-05-31')


def test_a_catalog_answer_cannot_redirect_radar_downloads(radar):
    radar.during = [scene('2025-08-07T00:20:01Z', 19, host='https://sentinel1euwestrtc.blob.core.windows.net.example/')]
    with pytest.raises(OSError, match='host'):
        mark('2025-08-07T00:19:54Z')
