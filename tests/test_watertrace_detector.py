"""Learned-detector contracts: tiling, abstention, provenance and explicit selection."""
import hashlib
import json

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from watertrace import detector
from watertrace.detector import DEFAULT_DETECTOR, LEARNED_POLICY, MARGIN, TILE, classify_learned, decide, prepare, tile_spans, water_logits
from watertrace.engine import POLICY, read_raster
from watertrace.lab import encode, synthetic_inputs
from watertrace.main import app
from watertrace.service import run_analysis

NORMALIZATION = [{'low': -30., 'high': 0., 'mean': -10., 'std': 5.}, {'low': -40., 'high': -5., 'mean': -17., 'std': 5.}]
SPEC = {'abstention_half_width': .2, 'supported_range_db': [[-30, 0], [-40, 0], [0, 20]]}

# The trained weights are not distributed with the repository.
needs_weights = pytest.mark.skipif(not (detector.MODELS / f'{LEARNED_POLICY}.onnx').exists(), reason='trained weights not installed')


def scene(height=64, width=64, vv=-8., vh=-15.):
    rng = np.random.default_rng(1)
    data = np.stack([np.full((height, width), v, np.float32) for v in (vv, vh)])
    return data + rng.normal(0, .5, data.shape).astype(np.float32)


@pytest.mark.parametrize('size', [16, 511, 512, 513, 640, 896, 897, 1414, 3000])
def test_tiles_own_every_pixel_once_with_context(size):
    spans = tile_spans(size)
    assert spans[0][1] == 0 and spans[-1][2] == size
    assert all(a[2] == b[1] for a, b in zip(spans, spans[1:]))
    for start, first, end in spans:
        assert start >= 0 and start <= first < end <= start + TILE
        assert start + TILE <= size or len(spans) == 1
        # Interior cuts keep surrounding context, so no seam sits at a tile edge.
        assert first == 0 or first - start >= MARGIN - 1
        assert end == size or start + TILE - end >= MARGIN - 1


class EchoNet:
    """Returns normalized VV, exposing any misplaced or unowned tile."""
    def setInput(self, tile):
        assert tile.shape == (1, 3, TILE, TILE)
        self.tile = tile.copy()

    def forward(self):
        return self.tile[:, :1]


@pytest.mark.parametrize('shape', [(40, 70), (512, 512), (600, 1300)])
def test_tiled_output_stays_aligned_with_the_raster(shape):
    raster = read_raster(encode(scene(*shape)))
    spec = {'normalization': NORMALIZATION}
    expected = prepare(raster.bands, raster.valid, NORMALIZATION)[0]
    assert np.array_equal(water_logits(raster, EchoNet(), spec), expected)


def test_prepare_marks_invalid_pixels_and_never_invents_values():
    bands = scene()
    valid = np.ones((64, 64), bool)
    valid[10:20, 10:20] = False
    bands[:, ~valid] = np.nan
    result = prepare(bands, valid, NORMALIZATION)
    assert np.isfinite(result).all()
    assert (result[:, ~valid] == 0).all() and (result[2, valid] == 1).all()


def test_abstains_near_the_boundary_and_on_tiny_components():
    raster = read_raster(encode(scene()))
    probability = np.full((64, 64), .1, np.float32)
    probability[5:15, 5:15] = .95       # clear water
    probability[30:40, 30:40] = .55     # inside the abstention band
    probability[50:52, 50:52] = .95     # four isolated pixels
    classes = decide(probability, raster, SPEC)
    assert (classes[5:15, 5:15] == 2).all()
    assert (classes[30:40, 30:40] == 0).all()
    assert (classes[50:52, 50:52] == 0).all()
    assert classes[25, 5] == 1
    assert (classes[0] == 0).all() and (classes[:, -1] == 0).all()


def test_missing_or_out_of_range_radar_is_unknown_even_when_the_network_is_certain():
    data = scene()
    data[:, 20:30, 20:30] = -9999
    data[0, 40:50, 40:50] = -5
    data[1, 40:50, 40:50] = -35  # VV-VH far beyond the training range
    classes = decide(np.full((64, 64), .99, np.float32), read_raster(encode(data)), SPEC)
    assert (classes[19:31, 19:31] == 0).all()
    assert (classes[41:49, 41:49] == 0).all()
    assert classes[10, 10] == 2


@needs_weights
def test_installed_weights_match_metadata_and_detect_obvious_water():
    net, spec = detector.load_model()
    raw = (detector.MODELS / f'{LEARNED_POLICY}.onnx').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == spec['onnx_sha256']
    data = scene(256, 256)
    data[0, 60:200, 60:200] -= 12
    data[1, 60:200, 60:200] -= 12
    classes, policy = classify_learned(read_raster(encode(data)))
    assert (classes[80:180, 80:180] == 2).mean() > .95
    assert (classes[5:40, 5:250] == 2).mean() < .01
    assert policy['model_sha256'] == spec['onnx_sha256']


def test_tampered_or_missing_weights_fail_closed(tmp_path, monkeypatch):
    (tmp_path / f'{LEARNED_POLICY}.json').write_bytes((detector.MODELS / f'{LEARNED_POLICY}.json').read_bytes())
    (tmp_path / f'{LEARNED_POLICY}.onnx').write_bytes(b'not the recorded weights')
    monkeypatch.setattr(detector, 'MODELS', tmp_path)
    detector.load_model.cache_clear()
    try:
        with pytest.raises(detector.ModelUnavailable, match='digest'):
            detector.load_model()
        (tmp_path / f'{LEARNED_POLICY}.onnx').unlink()
        with TestClient(app) as client:
            files = {'current': ('a.tif', synthetic_inputs('new-water')[0])}
            response = client.post('/api/analyze', files=files, data={'detector': 'learned'})
            assert response.status_code == 503  # No silent fallback to a different method.
            assert client.post('/api/analyze', files=files, data={'detector': 'threshold'}).status_code == 200
    finally:
        detector.load_model.cache_clear()


@needs_weights
def test_learned_reports_name_the_detector_and_its_weights():
    raw, options = synthetic_inputs('new-water')
    learned = run_analysis(raw, detector='learned', **options)
    assert learned['engine']['policy'] == LEARNED_POLICY
    assert learned['reference_policy']['model_sha256'] == learned['policy']['model_sha256']
    json.dumps({k: v for k, v in learned.items() if k != 'images'}, allow_nan=False)
    with TestClient(app) as client:
        response = client.post('/api/analyze', files={'current': ('a.tif', raw)}, data={'detector': 'learned'})
    assert response.json()['engine']['policy'] == LEARNED_POLICY


def test_detector_is_explicit_in_reports_and_validated_by_the_api():
    raw, options = synthetic_inputs('new-water')
    assert run_analysis(raw, **options)['engine']['policy'] == POLICY  # Frozen replays keep v1.
    with TestClient(app) as client:
        files = {'current': ('a.tif', raw)}
        assert client.post('/api/analyze', files=files, data={'detector': 'other'}).status_code == 422
        policies = {name: client.post('/api/analyze', files=files, data={'detector': name} if name else {}).json()['engine']['policy']
                    for name in ('threshold', None)}
        page = client.get('/radar').text
    assert policies['threshold'] == POLICY
    assert policies[None] == policies[DEFAULT_DETECTOR]
    assert f'<option value="{DEFAULT_DETECTOR}" selected>' in page


def test_radar_page_offers_the_learned_detector_only_when_it_is_installed(tmp_path, monkeypatch):
    option = 'value="learned"'
    monkeypatch.setattr(detector, 'MODELS', tmp_path)
    with TestClient(app) as client:
        assert option not in client.get('/radar').text
        (tmp_path / f'{LEARNED_POLICY}.onnx').touch()
        assert option in client.get('/radar').text
