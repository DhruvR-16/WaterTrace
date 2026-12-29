"""Train the five recorded flood model v3 candidates and export the chosen one. Never reads a test square.

Needs requirements-train.txt in a separate environment and the dataset from build_flood_dataset.py.
The rules were written before training: docs/WATERTRACE_FLOOD_MODEL.md.
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys
import time

import numpy as np
import torch
from torch import nn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from build_flood_dataset import IGNORE, NOT_WATER, WATER, WET, squares as records
from train_watertrace_model import UNet, loss_fn
from watertrace.detector import TILE
from watertrace.flood_model import POLICY, prepare

CROP, BATCH, RIGHT, TIE = 256, 16, .97, .01
PRETRAINED = 'mobilenet_v2'  # Its encoder starts from ImageNet photos instead of random numbers.
CANDIDATES = [(1, 16), (1, 32), (2, 16), (2, 32), (2, PRETRAINED)]  # Radar images read, and U-Net width or encoder.


def build(images, network, weights='imagenet'):
    if network == PRETRAINED:
        import segmentation_models_pytorch as smp
        return smp.Unet(network, encoder_weights=weights, in_channels=3 * images, classes=1)
    return UNet(network, 3 * images)


def load(data, split):
    """Squares of one split. Usual rivers and ponds are not used as "not water", because algae hides them in a photo."""
    squares = []
    for row in records(data, (split,)):
        with np.load(data / 'chips' / f"{row['id']}.npz") as saved, np.load(data / 'copernicus' / f"{row['id']}.npz") as layers:
            label, usual = saved['label'], np.isin(layers['reference_water_mask'], (1, 2))
            label[usual & ((label == NOT_WATER) if split == 'train' else True)] = IGNORE  # Validation is scored like the test.
            squares.append({'id': row['id'], 'region': row['region'], 'label': label, **{k: saved[k].astype(np.float32) for k in ('during', 'before')}})
    return squares


def input_scaling(squares):
    result = []
    for band in range(2):
        values = np.concatenate([s[name][band].ravel()[::11] for s in squares for name in ('during', 'before')])
        low, high = np.nanquantile(values, [.0005, .9995])
        values = np.clip(values[np.isfinite(values)], low, high)
        result.append({key: round(float(v), 4) for key, v in (('low', low), ('high', high), ('mean', values.mean()), ('std', values.std()))})
    return result


def batches(squares, images, scaling, rng):
    """Random turned and flipped crops; half are centred on open water, which is the rarer class."""
    wet = [np.flatnonzero(s['label'] == WATER) for s in squares]
    wet_squares = [i for i, w in enumerate(wet) if len(w)]
    while True:
        xs, ys = [], []
        for slot in range(BATCH):
            i = int(rng.choice(wet_squares) if slot % 2 else rng.integers(len(squares)))
            size = squares[i]['label'].shape[0]
            corner = rng.integers(0, size - CROP + 1, 2)
            if slot % 2:
                corner = np.clip(np.array(divmod(int(rng.choice(wet[i])), size)) - rng.integers(0, CROP, 2), 0, size - CROP)
            window = np.s_[corner[0]:corner[0] + CROP, corner[1]:corner[1] + CROP]
            label = squares[i]['label'][window]
            truth = np.select([label == WATER, label == NOT_WATER], [1, 0], -1)
            bands = []
            for name in ('during', 'before')[:images]:
                image = squares[i][name][(slice(None), *window)]
                # Calibration offsets per image and band, plus mild extra speckle.
                image = image + rng.normal(0, .5, (2, 1, 1)).astype(np.float32)
                bands.append(image + rng.normal(0, rng.uniform(0, .6), image.shape).astype(np.float32))
            if images == 2 and rng.random() < .1:
                bands[1] = np.full_like(bands[1], np.nan)  # Learn to cope without a dry-season image.
            turns, x = int(rng.integers(4)), prepare(bands, scaling)
            x, truth = np.rot90(x, turns, (1, 2)), np.rot90(truth, turns)
            if rng.random() < .5:
                x, truth = x[:, :, ::-1], truth[:, ::-1]
            xs.append(x.copy())
            ys.append(truth.copy())
        yield torch.from_numpy(np.stack(xs)), torch.from_numpy(np.stack(ys)).float()


@torch.no_grad()
def predict(model, squares, images, scaling, device):
    model.eval()
    logits = [model(torch.from_numpy(prepare([s['during'], s['before']][:images], scaling))[None].to(device))[0, 0].cpu().numpy() for s in squares]
    model.train()
    return logits


def best_threshold(squares, logits):
    """Lowest threshold at which 97% of marked pixels are right, and the share of open water found there."""
    labels = np.concatenate([s['label'].ravel() for s in squares])
    values = np.concatenate([v.ravel() for v in logits])
    edges = np.round(np.arange(-8, 8.01, .05), 2)
    # Column 0: open water, 1: wet or mixed, 2: not water. Row n: marked at threshold n.
    marked = np.stack([np.histogram(np.clip(values[labels == c], -8, 7.99), edges)[0][::-1].cumsum()[::-1] for c in (WATER, WET, NOT_WATER)], 1)
    right = marked[:, :2].sum(1) / np.maximum(marked.sum(1), 1)
    found = marked[:, 0] / (labels == WATER).sum()
    good = np.flatnonzero((right >= RIGHT) & (marked.sum(1) > 0))
    n = good[0] if len(good) else int(right.argmax())
    return {'water_logit': float(edges[n]), 'found': round(float(found[n]), 4), 'right': round(float(right[n]), 4)}


def train(images, network, squares, valid, scaling, steps, seed, device):
    torch.manual_seed(seed)
    source = batches(squares, images, scaling, np.random.default_rng(seed))
    model, averaged = (build(images, network).to(device) for _ in range(2))
    live = [v for v in model.state_dict().values() if v.is_floating_point()]
    average = [v.detach().clone() for v in live]
    optimizer = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-2)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimizer, 2e-3, total_steps=steps, pct_start=.1)
    best, history, started = None, [], time.perf_counter()
    for step in range(1, steps + 1):
        x, y = next(source)
        loss = loss_fn(model(x.to(device))[:, 0], y.to(device))
        optimizer.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.)
        optimizer.step()
        schedule.step()
        with torch.no_grad():  # Warm up the averaging window, or untrained early weights dominate it.
            torch._foreach_lerp_(average, live, max(.005, 9 / (10 + step)))
        if step % 200 == 0 or step == steps:
            averages = iter(average)
            averaged.load_state_dict({k: next(averages) if v.is_floating_point() else v for k, v in model.state_dict().items()})
            score = best_threshold(valid, predict(averaged, valid, images, scaling, device))
            history.append({'step': step, 'loss': round(loss.item(), 4), **score, 'seconds': round(time.perf_counter() - started)})
            print(json.dumps({'images': images, 'network': network, **history[-1]}), flush=True)
            key = (score['right'] >= RIGHT, score['found'])
            if best is None or key > best[0]:
                best = key, score, step, {k: v.detach().cpu().clone() for k, v in averaged.state_dict().items()}
    return {'images': images, 'network': network, 'parameters': sum(p.numel() for p in model.parameters()), **best[1],
            'selected_step': best[2], 'history': history}, best[3]


def pick(results):
    """Most water found at 97% right; within one point, the smaller model."""
    good = [r for r in results if r['right'] >= RIGHT] or results
    top = max(r['found'] for r in good)
    return min((r for r in good if r['found'] >= top - TIE), key=lambda r: (r['parameters'], -r['found']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=ROOT / 'data/flood-districts')
    parser.add_argument('--output', type=Path, required=True, help='New directory for weights, metadata and log')
    parser.add_argument('--steps', type=int, default=4000)
    parser.add_argument('--seed', type=int, default=0)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    device = 'mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu'
    squares, valid = load(args.data, 'train'), load(args.data, 'valid')
    scaling, results, weights = input_scaling(squares), [], []
    print(json.dumps({'train': len(squares), 'valid': len(valid), 'device': device, 'scaling': scaling}), flush=True)
    for images, network in CANDIDATES:
        result, state = train(images, network, squares, valid, scaling, args.steps, args.seed, device)
        torch.save(state, args.output / f'images{images}-{network}.pt')
        results.append(result)
        weights.append(state)
    chosen = pick(results)
    model = build(chosen['images'], chosen['network'], None)
    model.load_state_dict(weights[results.index(chosen)])
    path = args.output / f'{POLICY}.onnx'
    torch.onnx.export(model.eval(), (torch.zeros(1, 3 * chosen['images'], TILE, TILE),), str(path), input_names=['radar'],
                      output_names=['logit'], opset_version=17, dynamo=False)
    spec = {'policy': POLICY, 'images': chosen['images'], 'normalization': scaling, 'water_logit': chosen['water_logit'],
            'onnx_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'training': {'train_squares': len(squares), 'valid_squares': len(valid), 'network': chosen['network'], 'parameters': chosen['parameters'],
                         'steps': args.steps, 'selected_step': chosen['selected_step'], 'seed': args.seed, 'torch': torch.__version__,
                         'python': platform.python_version(), 'device': device}, 'candidates': results}
    (args.output / f'{POLICY}.json').write_text(json.dumps(spec, indent=2) + '\n')
    print(json.dumps({k: v for k, v in chosen.items() if k != 'history'}), flush=True)


if __name__ == '__main__':
    main()
