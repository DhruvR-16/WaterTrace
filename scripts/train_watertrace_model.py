"""Train, calibrate and export the learned detector. Reads train and valid only.

Needs requirements-train.txt in a separate environment; the app never imports torch.
The protocol is recorded in docs/WATERTRACE_LEARNED_MODEL.md.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import platform
import sys
import time

import numpy as np
import rasterio
import torch
from torch import nn
from torch.nn import functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from watertrace.detector import LEARNED_POLICY, TILE, decide, prepare, range_features
from watertrace.engine import InvalidRaster, read_raster

HAND = 'data/flood_events/HandLabeled'
CROP, BATCH, WORKERS = 256, 16, 4


class Block(nn.Sequential):
    def __init__(self, inputs, outputs):
        super().__init__(nn.Conv2d(inputs, outputs, 3, padding=1, bias=False), nn.BatchNorm2d(outputs), nn.ReLU(),
                         nn.Conv2d(outputs, outputs, 3, padding=1, bias=False), nn.BatchNorm2d(outputs), nn.ReLU())


class UNet(nn.Module):
    def __init__(self, width, inputs=3):
        super().__init__()
        sizes = [width, width * 2, width * 4, width * 8, width * 8]
        self.down = nn.ModuleList(Block(a, b) for a, b in zip([inputs, *sizes], sizes))
        self.up = nn.ModuleList(Block(deep + skip, skip) for deep, skip in zip(sizes[:0:-1], sizes[-2::-1]))
        self.head = nn.Conv2d(width, 1, 1)

    def forward(self, x):
        skips = []
        for index, block in enumerate(self.down):
            x = block(x if index == 0 else F.max_pool2d(x, 2))
            skips.append(x)
        x = skips.pop()
        for block in self.up:
            x = block(torch.cat([F.interpolate(x, scale_factor=2, mode='nearest'), skips.pop()], 1))
        return self.head(x)


def load(data, split):
    def read(pair):
        image, label = pair
        with rasterio.open(data / HAND / 'LabelHand' / label) as source:
            truth = source.read(1).astype(np.int8)
        try:
            raster = read_raster((data / HAND / 'S1Hand' / image).read_bytes())
        except InvalidRaster:
            raster = None  # Same admission policy as the app: scored as wholly unknown.
        return {'image': image, 'event': image.split('_')[0], 'raster': raster, 'truth': truth}
    pairs = json.loads((data / f'{split}-manifest.json').read_text())['pairs']
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(read, pairs))


def input_statistics(chips):
    """Normalization and supported range, from training pixels only."""
    rng = np.random.default_rng(0)
    raw, smooth = [], []
    for chip in chips:
        raster = chip['raster']
        picks = rng.choice(np.flatnonzero(raster.valid), 20000)
        raw.append(raster.bands.reshape(2, -1)[:, picks])
        smooth.append(np.stack(range_features(raster.bands, raster.valid)).reshape(3, -1)[:, picks])
    raw, smooth = np.concatenate(raw, 1), np.concatenate(smooth, 1)
    normalization = []
    for band in raw:
        low, high = np.quantile(band, [.0005, .9995])
        clipped = np.clip(band, low, high)
        normalization.append({'low': round(float(low), 4), 'high': round(float(high), 4),
                              'mean': round(float(clipped.mean()), 4), 'std': round(float(clipped.std()), 4)})
    limits = [[round(float(v), 4) for v in np.quantile(f, [.0001, .9999])] for f in smooth]
    return normalization, limits


def batches(chips, normalization, rng):
    """Random augmented crops; half are centred on labeled water, which is only ~10% of pixels."""
    inputs = [c['raster'].bands for c in chips]
    wet = [np.flatnonzero(c['truth'] == 1) for c in chips]
    wet_chips = [i for i, w in enumerate(wet) if len(w)]
    while True:
        xs, ys = [], []
        for slot in range(BATCH):
            i = int(rng.choice(wet_chips) if slot % 2 else rng.integers(len(chips)))
            height, width = chips[i]['truth'].shape
            if slot % 2:
                y, x = divmod(int(rng.choice(wet[i])), width)
                top, left = y - rng.integers(CROP), x - rng.integers(CROP)
            else:
                top, left = rng.integers(height - CROP + 1), rng.integers(width - CROP + 1)
            top, left = int(np.clip(top, 0, height - CROP)), int(np.clip(left, 0, width - CROP))
            window = np.s_[top:top + CROP, left:left + CROP]
            valid = chips[i]['raster'].valid[window].copy()
            truth = chips[i]['truth'][window].copy()
            # Calibration offsets per band, plus mild extra speckle.
            bands = inputs[i][(slice(None), *window)] + rng.normal(0, .7, (2, 1, 1)).astype(np.float32)
            bands = bands + rng.normal(0, rng.uniform(0, .8), bands.shape).astype(np.float32)
            if rng.random() < .25:  # Missing swath edges and scenes smaller than one tile.
                axis, cut = rng.integers(2), int(rng.integers(8, CROP // 2))
                strip = np.s_[-cut:] if axis else np.s_[:, -cut:]
                valid[strip] = False
            truth[~valid] = -1
            image = prepare(bands, valid, normalization)
            turns = int(rng.integers(4))
            image, truth = np.rot90(image, turns, (1, 2)), np.rot90(truth, turns)
            if rng.random() < .5:
                image, truth = image[:, :, ::-1], truth[:, ::-1]
            xs.append(image.copy())
            ys.append(truth.copy())
        yield torch.from_numpy(np.stack(xs)), torch.from_numpy(np.stack(ys)).float()


def loss_fn(logits, truth):
    mask = (truth >= 0).float()
    target = truth.clamp(min=0)
    bce = (F.binary_cross_entropy_with_logits(logits, target, reduction='none') * mask).sum() / mask.sum().clamp(min=1)
    p = torch.sigmoid(logits) * mask
    dice = 1 - (2 * (p * target).sum() + 1) / (p.sum() + target.sum() + 1)
    return bce + dice


@torch.no_grad()
def predict(model, chips, normalization, device):
    model.eval()
    results = []
    for chip in chips:
        if chip['raster'] is None:
            results.append(None)
            continue
        x = torch.from_numpy(prepare(chip['raster'].bands, chip['raster'].valid, normalization))[None].to(device)
        results.append(model(x)[0, 0].cpu().numpy())
    model.train()
    return results


def tally(chips, predictions):
    """predictions are 0/1/2 class maps; unknown water is missed water."""
    events = {}
    for chip, classes in zip(chips, predictions):
        truth = chip['truth']
        classes = np.zeros(truth.shape, np.uint8) if classes is None else classes
        labeled, wet, water = truth >= 0, truth == 1, classes == 2
        row = np.array([(wet & water).sum(), (labeled & ~wet & water).sum(), (wet & ~water).sum(),
                        labeled.sum(), (labeled & (classes != 0)).sum()], np.int64)
        events[chip['event']] = events.get(chip['event'], 0) + row
    iou = lambda c: c[0] / max(c[0] + c[1] + c[2], 1)
    total = sum(events.values())
    pooled, macro = iou(total), float(np.mean([iou(c) for c in events.values()]))
    return {'pooled_iou': float(pooled), 'event_mean_iou': macro, 'selection': float((pooled + macro) / 2),
            'precision': float(total[0] / max(total[0] + total[1], 1)), 'recall': float(total[0] / max(total[0] + total[2], 1)),
            'assessed': float(total[4] / total[3]), 'by_event': {k: round(float(iou(c)), 4) for k, c in sorted(events.items())}}


def raw_classes(logits):
    return [None if item is None else np.where(item > 0, 2, 1).astype(np.uint8) for item in logits]


def calibrate(chips, logits):
    """Two-parameter Platt scaling fitted on validation pixels."""
    rng = np.random.default_rng(0)
    xs, ys = [], []
    for chip, item in zip(chips, logits):
        if item is None:
            continue
        index = np.flatnonzero((chip['truth'] >= 0) & chip['raster'].valid)
        index = rng.choice(index, min(20000, len(index)), replace=False)
        xs.append(item.ravel()[index])
        ys.append(chip['truth'].ravel()[index])
    x, y = (torch.from_numpy(np.concatenate(v).astype(np.float64)) for v in (xs, ys))
    parameters = torch.tensor([1., 0.], dtype=torch.float64, requires_grad=True)
    optimizer = torch.optim.LBFGS([parameters], max_iter=100, line_search_fn='strong_wolfe')
    def closure():
        optimizer.zero_grad()
        loss = F.binary_cross_entropy_with_logits(parameters[0] * x + parameters[1], y)
        loss.backward()
        return loss
    optimizer.step(closure)
    return {'scale': round(float(parameters[0].detach()), 6), 'offset': round(float(parameters[1].detach()), 6)}


def choose_band(chips, logits, spec):
    """Largest abstention band allowed by the recorded protocol."""
    scale, offset = spec['calibration']['scale'], spec['calibration']['offset']
    probabilities = [None if v is None else 1 / (1 + np.exp(-np.clip(scale * v + offset, -30, 30))) for v in logits]
    curve = []
    for half_width in np.round(np.arange(0, .46, .05), 2):
        trial = {**spec, 'abstention_half_width': float(half_width)}
        with ThreadPoolExecutor(WORKERS) as pool:
            score = tally(chips, list(pool.map(lambda c, p: None if p is None else decide(p, c['raster'], trial), chips, probabilities)))
        curve.append({'half_width': float(half_width), **{k: round(score[k], 5) for k in
                      ('pooled_iou', 'event_mean_iou', 'precision', 'recall', 'assessed')}})
    allowed = [r for r in curve if r['pooled_iou'] >= curve[0]['pooled_iou'] - .01 and r['assessed'] >= .9]
    return (allowed[-1] if allowed else curve[0])['half_width'], curve


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=ROOT / 'data/watertrace')
    parser.add_argument('--output', type=Path, required=True, help='New directory for weights, metadata and log')
    parser.add_argument('--width', type=int, default=16)
    parser.add_argument('--steps', type=int, default=2400)
    parser.add_argument('--seed', type=int, default=0)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    device = 'mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu'
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    train = [c for c in load(args.data, 'train') if c['raster'] is not None and (c['truth'] >= 0).any()]
    valid = load(args.data, 'valid')
    normalization, limits = input_statistics(train)
    model = UNet(args.width).to(device)
    averaged_model = UNet(args.width).to(device)
    live = [v for v in model.state_dict().values() if v.is_floating_point()]
    average = [v.detach().clone() for v in live]
    optimizer = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-2)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimizer, 2e-3, total_steps=args.steps, pct_start=.1)
    best, history, started = None, [], time.perf_counter()
    source, running = batches(train, normalization, rng), 0.
    for step in range(1, args.steps + 1):
        x, y = next(source)
        loss = loss_fn(model(x.to(device))[:, 0], y.to(device))
        optimizer.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.)
        optimizer.step()
        schedule.step()
        # Warm up the averaging window, or untrained early weights dominate it.
        with torch.no_grad():
            torch._foreach_lerp_(average, live, max(.002, 9 / (10 + step)))
        if step % 20 == 0:
            running += loss.item()
        if step % 300 == 0 or step == args.steps:
            averages = iter(average)
            averaged_model.load_state_dict({k: next(averages) if v.is_floating_point() else v for k, v in model.state_dict().items()})
            score = tally(valid, raw_classes(predict(averaged_model, valid, normalization, device)))
            history.append({'step': step, 'loss': round(running / 15, 4), **{k: round(score[k], 4) for k in
                            ('selection', 'pooled_iou', 'event_mean_iou', 'precision', 'recall')}})
            running = 0.
            print(json.dumps({**history[-1], 'seconds': round(time.perf_counter() - started)}), flush=True)
            if best is None or score['selection'] > best[0]:
                best = (score['selection'], step, {k: v.detach().cpu().clone() for k, v in averaged_model.state_dict().items()})
    model = UNet(args.width)
    model.load_state_dict(best[2])
    torch.save(best[2], args.output / 'weights.pt')
    logits = predict(model.to(device), valid, normalization, device)
    spec = {'policy': LEARNED_POLICY, 'normalization': normalization, 'supported_range_db': limits,
            'calibration': calibrate(valid, logits)}
    spec['abstention_half_width'], curve = choose_band(valid, logits, spec)
    path = args.output / f'{LEARNED_POLICY}.onnx'
    model = model.cpu().eval()
    torch.onnx.export(model, (torch.zeros(1, 3, TILE, TILE),), str(path), input_names=['radar'], output_names=['logit'],
                      opset_version=17, dynamo=False)
    manifests = {s: hashlib.sha256((args.data / f'{s}-manifest.json').read_bytes()).hexdigest() for s in ('train', 'valid')}
    spec.update(onnx_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), training={
        'dataset': 'Sen1Floods11 v1.1 hand labels', 'train_chips': len(train), 'valid_chips': len(valid),
        'manifest_sha256': manifests, 'width': args.width, 'parameters': sum(p.numel() for p in model.parameters()),
        'steps': args.steps, 'selected_step': best[1], 'seed': args.seed, 'torch': torch.__version__,
        'python': platform.python_version(), 'device': device, 'seconds': round(time.perf_counter() - started)},
        validation={'abstention_curve': curve, 'history': history})
    (args.output / f'{LEARNED_POLICY}.json').write_text(json.dumps(spec, indent=2) + '\n')
    print(json.dumps({'selected_step': best[1], 'selection': round(best[0], 4), 'half_width': spec['abstention_half_width'],
                      'parameters': spec['training']['parameters'], 'bytes': path.stat().st_size}))


if __name__ == '__main__':
    main()
