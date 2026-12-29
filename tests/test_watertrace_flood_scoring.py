import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from evaluate_flood_model import compare, copernicus_map, counts, gain_interval, summary

DRY, WATER, WET, IGNORE = 0, 1, 2, 255


def test_unread_land_counts_as_not_found_and_usual_water_is_left_out():
    label = np.array([[WATER, WATER, WATER, WATER, DRY, WET, IGNORE]], np.uint8)
    marked = np.array([[1, 0, 255, 1, 1, 1, 1]], np.uint8)
    usual = np.array([[0, 0, 0, 1, 0, 0, 0]], bool)
    row = counts(marked, label, usual)
    assert row == {'water': 3, 'found': 1, 'marked': 3, 'right': 2, 'open': 1}
    assert summary([row, row])['found'] == round(1 / 3, 4)
    assert summary([row])['right'] == round(2 / 3, 4)


def test_copernicus_gets_both_layers_and_excluded_land_is_unread():
    layers = {'ensemble_flood_extent': np.array([[1, 0, 0, 0, 255]]), 'ensemble_water_extent': np.array([[0, 1, 0, 0, 255]]),
              'exclusion_mask': np.array([[0, 0, 0, 1, 0]]), 'reference_water_mask': np.array([[0, 0, 0, 0, 0]])}
    assert copernicus_map(layers).tolist() == [[1, 1, 0, 255, 255]]


def test_interval_resamples_whole_dates():
    better = {'water': 100, 'found': 80, 'marked': 80, 'right': 80, 'open': 80}
    worse = {**better, 'found': 50}
    low, high = gain_interval([better] * 4, [worse] * 4, ['a', 'a', 'b', 'c'])
    assert low == high == .3


def test_shared_land_leaves_out_what_copernicus_did_not_judge_for_both_maps():
    label = np.full((1, 4), WATER, np.uint8)
    ours, theirs = np.array([[1, 0, 1, 1]], np.uint8), np.array([[1, 1, 255, 255]], np.uint8)
    scores = compare({'v3': ours, 'copernicus': theirs}, label, np.zeros((1, 4), bool))
    assert [scores[name]['found'] / scores[name]['water'] for name in ('v3', 'copernicus')] == [.75, .5]
    assert [scores[name]['found'] / scores[name]['water'] for name in ('v3_shared', 'copernicus_shared')] == [.5, 1]
