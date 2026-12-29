"""Score flood model v3 against the Copernicus map of the same satellite pass, on places it never saw.

Uses the app's own code path (OpenCV), not PyTorch. Rules: docs/WATERTRACE_FLOOD_MODEL.md.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from build_flood_dataset import IGNORE, NOT_WATER, WATER, squares
from watertrace import flood_model
from watertrace.flood_model import UNKNOWN

SPLITS = ('test-2026', 'test-unseen')


def copernicus_map(layers):
    """1 water, 0 none seen, 255 not assessed. Copernicus writes 0 for land it excludes, so the mask decides."""
    flood, water = layers['ensemble_flood_extent'], layers['ensemble_water_extent']
    marked = (flood == 1) | (water == 1)
    unread = (layers['exclusion_mask'] != 0) | ((flood == 255) & (water == 255))
    return np.where(marked, 1, np.where(unread, UNKNOWN, 0)).astype(np.uint8)


def counts(marked, label, usual):
    use = (label != IGNORE) & ~usual
    wet, shown = use & (label == WATER), use & (marked == 1)
    row = {'water': wet, 'found': wet & shown, 'marked': shown,
           'right': shown & (label != NOT_WATER), 'open': shown & (label == WATER)}
    return {key: int(value.sum()) for key, value in row.items()}


def compare(maps, label, usual):
    """Counts of every map, and again for ours and theirs only on land that Copernicus judged."""
    unread = maps['copernicus'] == UNKNOWN
    return {name: counts(marked, label, usual) for name, marked in maps.items()} | {
        f'{name}_shared': counts(maps[name], label, usual | unread) for name in ('v3', 'copernicus')}


def summary(rows):
    total = {key: sum(row[key] for row in rows) for key in rows[0]}
    share = lambda a, b: round(a / b, 4) if b else None
    return {'found': share(total['found'], total['water']),
            'right': share(total['right'], total['marked']), 'open_water_only': share(total['open'], total['marked']),
            'open_water_ha': round(total['water'] * .04), 'marked_ha': round(total['marked'] * .04)}


def gain_interval(ours, theirs, dates, draws=5000):
    """95% interval of the extra share of open water found, resampling whole photo dates."""
    names = sorted(set(dates))
    table = np.array([[sum(row[key] for row, date in zip(rows, dates) if date == name) for name in names]
                      for rows, key in ((ours, 'found'), (theirs, 'found'), (ours, 'water'))])
    picks = np.random.default_rng(0).integers(0, len(names), (draws, len(names)))
    our, their, water = table[:, picks].sum(2)
    gains = (our - their)[water > 0] / water[water > 0]
    return [round(float(v), 4) for v in np.quantile(gains, [.025, .975])]


def load(data, splits):
    rows = squares(data, splits)
    for row in rows:
        with np.load(data / 'chips' / f"{row['id']}.npz") as saved:
            row |= {key: saved[key] for key in saved.files}
        row['during'], row['before'] = row['during'].astype(np.float32), row['before'].astype(np.float32)
    return rows


def simple_threshold(data):
    """Darkest-is-water on the monsoon VV image: the brightest cut at which 97% of marked validation pixels are right."""
    rows = load(data, ('valid',))
    for row in rows:
        with np.load(data / 'copernicus' / f"{row['id']}.npz") as layers:
            row['label'][np.isin(layers['reference_water_mask'], (1, 2))] = IGNORE
    labels, values = (np.concatenate([row[key].ravel() if key == 'label' else row[key][0].ravel() for row in rows]) for key in ('label', 'during'))
    for cut in np.arange(-10, -30, -.1):
        shown = (values < cut) & (labels != IGNORE)
        if shown.sum() and (labels[shown] != NOT_WATER).mean() >= .97:
            return round(float(cut), 1)
    return -30.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=ROOT / 'data/flood-districts')
    parser.add_argument('--model', type=Path, default=flood_model.MODELS, help='Folder with the .onnx and .json')
    parser.add_argument('--output', type=Path, required=True, help='New JSON file')
    args = parser.parse_args()
    flood_model.MODELS = args.model
    cut, spec = simple_threshold(args.data), flood_model.load_model()[1]
    report = {'model_sha256': spec['onnx_sha256'], 'simple_threshold_vv_db': cut, 'splits': {}, 'squares': []}
    for split in SPLITS:
        table, dates = {name: [] for name in ('v3', 'copernicus', 'threshold', 'v3_shared', 'copernicus_shared')}, []
        for row in load(args.data, (split,)):
            with np.load(args.data / 'copernicus' / f"{row['id']}.npz") as saved:
                layers = dict(saved)
            usual = np.isin(layers['reference_water_mask'], (1, 2))
            maps = {'v3': flood_model.water_map(row['during'], row['before']), 'copernicus': copernicus_map(layers),
                    'threshold': (row['during'][0] < cut).astype(np.uint8)}
            scores = compare(maps, row['label'], usual)
            for name, score in scores.items():
                table[name].append(score)
            dates.append(f"{row['region']} {row['photo_time'][:10]}")
            report['squares'].append({key: row[key] for key in ('id', 'split', 'region', 'bounds', 'photo_time', 'radar_time')} | scores)
        ours, theirs = summary(table['v3']), summary(table['copernicus'])
        gain, interval = round(ours['found'] - theirs['found'], 4), gain_interval(table['v3'], table['copernicus'], dates)
        regions = sorted({s['region'] for s in report['squares'] if s['split'] == split})
        report['splits'][split] = {
            'squares': len(dates), 'photo_dates': len(set(dates)),
            **{name: summary(rows) for name, rows in table.items()}, 'gain': gain, 'gain_interval_95': interval,
            'gain_interval_95_shared': gain_interval(table['v3_shared'], table['copernicus_shared'], dates),
            'by_region': {region: {name: summary([s[name] for s in report['squares'] if s['split'] == split and s['region'] == region]) for name in table} for region in regions},
            'passes_rule': bool(gain >= .10 and interval[0] > 0 and ours['right'] >= .95)}
    report['use_in_app'] = all(split['passes_rule'] for split in report['splits'].values())
    with args.output.open('x') as file:
        file.write(json.dumps(report, indent=2) + '\n')
    print(json.dumps({**report['splits'], 'use_in_app': report['use_in_app']}, indent=2))


if __name__ == '__main__':
    main()
