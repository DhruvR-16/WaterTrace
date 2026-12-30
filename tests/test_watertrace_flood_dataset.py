from types import SimpleNamespace

from watertrace import radar_fetch


def test_a_token_is_fetched_on_a_computer_that_has_just_started(monkeypatch):
    opened = []
    monkeypatch.setattr(radar_fetch.time, 'monotonic', lambda: 30.0)  # Seconds since the computer started.
    monkeypatch.setattr(radar_fetch, 'read', lambda url, *_, **__: opened.append(url))
    catalog = radar_fetch.Catalog()
    answer = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'token': 'fresh'})
    catalog.client = SimpleNamespace(get=lambda url: answer)

    catalog.read({'collection': 'sentinel-2-l2a', 'assets': {'SCL': {'href': 'https://example.test/scene.tif'}}}, 'SCL', None)

    assert opened == ['https://example.test/scene.tif?fresh']
