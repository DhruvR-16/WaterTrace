"""Make the pictures and numbers of the "Our model" page from a finished evaluation.

Shows the test squares with the most unusual water, whatever the model did there.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from build_flood_dataset import IGNORE, NOT_WATER, WATER
from evaluate_flood_model import SPLITS, copernicus_map, load, summary
from watertrace import flood_model
from watertrace.flood import INDIA

SHOWN = 6
FOUND, MISSED, WRONG = (234, 178, 74, 215), (51, 133, 255, 235), (170, 60, 230, 235)  # BGRA: blue, orange, magenta.


def paint(marked, label, usual):
    """Found, missed and wrongly marked water. Usual rivers and ponds are not judged, so they stay plain."""
    image = np.zeros((*label.shape, 4), np.uint8)
    judged, shown = (label != IGNORE) & ~usual, marked == 1
    image[judged & shown & (label != NOT_WATER)] = FOUND
    image[judged & ~shown & (label == WATER)] = MISSED
    image[judged & shown & (label == NOT_WATER)] = WRONG
    return image


def radar_picture(decibels):
    vv = np.nan_to_num(decibels[0].astype(np.float32), nan=-25)
    return (np.clip((vv + 25) / 22, 0, 1) * 255).astype(np.uint8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evaluation', type=Path)
    parser.add_argument('--data', type=Path, default=ROOT / 'data/flood-districts')
    parser.add_argument('--model', type=Path, default=flood_model.MODELS)
    parser.add_argument('--output', type=Path, default=ROOT / 'watertrace/static/flood-model')
    args = parser.parse_args()
    flood_model.MODELS = args.model
    report, spec = json.loads(args.evaluation.read_text()), flood_model.load_model()[1]
    if report['model_sha256'] != spec['onnx_sha256']:
        raise SystemExit('This evaluation belongs to other weights.')
    args.output.mkdir(exist_ok=True)
    scored = sorted(report['squares'], key=lambda s: -s['v3']['water'])[:SHOWN]
    places = {row['id']: row for row in load(args.data, SPLITS)}
    examples = []
    for number, square in enumerate(scored, 1):
        row = places[square['id']]
        with np.load(args.data / 'copernicus' / f"{row['id']}.npz") as saved:
            layers = dict(saved)
        usual = np.isin(layers['reference_water_mask'], (1, 2))
        photo = np.clip(row['photo'].transpose(1, 2, 0)[..., ::-1].astype(np.float32) * 1.25, 0, 255).astype(np.uint8)
        pictures = {'photo.jpg': photo, 'before.jpg': radar_picture(row['before']), 'during.jpg': radar_picture(row['during']),
                    'v3.png': paint(flood_model.water_map(row['during'], row['before']), row['label'], usual),
                    'copernicus.png': paint(copernicus_map(layers), row['label'], usual)}
        for name, picture in pictures.items():
            cv2.imwrite(str(args.output / f'{number}-{name}'), picture, [cv2.IMWRITE_JPEG_QUALITY, 82])
        taken, passed = (datetime.fromisoformat(row[key]) for key in ('photo_time', 'radar_time'))
        west, south, east, north = row['bounds']
        examples.append({'number': number, 'region': row['region'].replace('-', ' ').title(), 'split': row['split'], 'lat': round((south + north) / 2, 3),
                         'lon': round((west + east) / 2, 3), 'photo_time': taken.astimezone(INDIA).isoformat(timespec='minutes'),
                         'radar_time': passed.astimezone(INDIA).isoformat(timespec='minutes'), 'hours_apart': round(abs((taken - passed).total_seconds()) / 3600),
                         **{name: summary([square[name]]) for name in ('v3', 'copernicus')}})
    kept = {key: report[key] for key in ('use_in_app', 'splits')}
    (args.output / 'results.json').write_text(json.dumps({**kept, 'training': spec['training'] | {'images': spec['images']}, 'examples': examples}, indent=1) + '\n')


if __name__ == '__main__':
    main()
