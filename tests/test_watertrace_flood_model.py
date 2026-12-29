import hashlib
import json

import numpy as np
import pytest

from watertrace import flood_model
from watertrace.detector import ModelUnavailable

SCALE = [{'low': -30., 'high': 0., 'mean': -10., 'std': 5.}, {'low': -35., 'high': -5., 'mean': -17., 'std': 5.}]


def radar(vv, vh, size=8):
    return np.stack([np.full((size, size), vv), np.full((size, size), vh)]).astype(np.float32)


def test_input_is_monsoon_then_dry_season_each_with_its_own_coverage():
    during, before = radar(-20, -27), radar(-10, -17)
    before[1, 0, 0] = np.nan
    tensor = flood_model.prepare([during, before], SCALE)
    assert tensor.shape == (6, 8, 8) and tensor.dtype == np.float32
    assert tensor[:, 4, 4].tolist() == [-2, -2, 1, 0, 0, 1]
    assert tensor[3:, 0, 0].tolist() == [0, 0, 0]  # Missing in one band: not read in the other either.


def test_extreme_radar_is_clipped_to_the_training_range():
    assert flood_model.prepare([radar(40, 40)], SCALE)[:2, 0, 0].tolist() == pytest.approx([2, 2.4])


def test_changed_weights_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(flood_model, 'MODELS', tmp_path)
    flood_model.load_model.cache_clear()
    with pytest.raises(ModelUnavailable, match='missing'):
        flood_model.load_model()
    (tmp_path / 'flood-unet-v3.onnx').write_bytes(b'changed')
    (tmp_path / 'flood-unet-v3.json').write_text(json.dumps({'onnx_sha256': hashlib.sha256(b'original').hexdigest()}))
    with pytest.raises(ModelUnavailable, match='digest'):
        flood_model.load_model()


def test_places_without_radar_are_unknown_not_dry(monkeypatch):
    class Net:
        def setInput(self, tensor): self.shape = tensor.shape
        def forward(self): return np.where(np.arange(512) < 4, 3., -3.) * np.ones((1, 1, 512, 1), np.float32)
    monkeypatch.setattr(flood_model, 'load_model', lambda: (Net(), {'normalization': SCALE, 'images': 1, 'water_logit': 1.}))
    during = radar(-20, -27)
    during[0, 0] = np.nan
    water = flood_model.water_map(during, radar(-10, -17))
    assert (water[0] == flood_model.UNKNOWN).all()
    assert (water[1:, :4] == flood_model.WATER).all() and (water[1:, 4:] == flood_model.NOT_SEEN).all()
