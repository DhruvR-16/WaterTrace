"""Contracts of the "Our model" page: it is reachable, complete, and shows only published numbers."""
import json
from pathlib import Path
import re

from fastapi.testclient import TestClient

from watertrace.main import app

STATIC = Path(__file__).resolve().parents[1] / 'watertrace/static'
PICTURES = ('photo.jpg', 'before.jpg', 'during.jpg', 'v3.png', 'copernicus.png')


def test_page_is_served_and_linked_from_every_page():
    client = TestClient(app)
    assert client.get('/model').status_code == 200
    for path in ('/', '/radar', '/model'):
        assert 'href="/model"' in client.get(path).text


def test_script_uses_only_elements_that_exist():
    html = (STATIC / 'flood-model.html').read_text()
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)) and 'style=' not in html
    assert set(re.findall(r"\$\('([^']+)'\)", (STATIC / 'flood-model.js').read_text())) <= set(ids)


def test_every_example_has_its_pictures_and_scores():
    report = json.loads((STATIC / 'flood-model/results.json').read_text())
    assert set(report['splits']) == {'test-2026', 'test-unseen'}
    assert report['use_in_app'] == all(split['passes_rule'] for split in report['splits'].values())
    for example in report['examples']:
        assert {'found', 'right'} <= example['v3'].keys() & example['copernicus'].keys()
        for name in PICTURES:
            assert (STATIC / f"flood-model/{example['number']}-{name}").stat().st_size > 0
