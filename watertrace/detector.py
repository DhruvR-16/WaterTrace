"""Learned surface-water detector: a compact U-Net executed by OpenCV DNN.

Returns the same states as the v1 threshold screen: 0 unknown, 1 no water, 2 water.
Labels are used only by scripts/train_watertrace_model.py, never here.
"""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from threading import Lock

import cv2
import numpy as np

MODELS = Path(__file__).parent / 'models'
LEARNED_POLICY = 'surface-water-unet-v2'
# v2 missed the recorded promotion rule on the unseen Bolivia event: see the model card.
DEFAULT_DETECTOR = 'threshold'
TILE, MARGIN = 512, 64
MINIMUM_COMPONENT = 9
# cv2.dnn networks hold mutable buffers: one forward pass at a time.
LOCK = Lock()


class ModelUnavailable(RuntimeError):
    pass


def prepare(bands, valid, normalization):
    """Network input: normalized VV, normalized VH, validity. Shared with training."""
    result = np.zeros((3, *valid.shape), np.float32)
    for index, stats in enumerate(normalization):
        scaled = (np.clip(bands[index], stats['low'], stats['high']) - stats['mean']) / stats['std']
        result[index][valid] = scaled[valid]
    result[2] = valid
    return result


def range_features(bands, valid):
    """Speckle-reduced VV, VH and VV-VH used only for the out-of-range check."""
    vv, vh = (cv2.medianBlur(np.where(valid, band, np.median(band[valid])).astype(np.float32), 3)
              for band in bands)
    return vv, vh, vv - vh


@lru_cache(maxsize=1)
def load_model():
    """Load weights only if they match the digest recorded beside them."""
    try:
        spec = json.loads((MODELS / f'{LEARNED_POLICY}.json').read_text(encoding='utf-8'))
        raw = (MODELS / f'{LEARNED_POLICY}.onnx').read_bytes()
    except (OSError, ValueError):
        raise ModelUnavailable('Learned detector files are missing or unreadable.') from None
    if hashlib.sha256(raw).hexdigest() != spec['onnx_sha256']:
        raise ModelUnavailable('Learned detector weights do not match their recorded digest.')
    return cv2.dnn.readNetFromONNX(np.frombuffer(raw, np.uint8)), spec


def tile_spans(size):
    """(tile start, first owned pixel, end of owned pixels), cutting mid-overlap."""
    if size <= TILE:
        return [(0, 0, size)]
    count = math.ceil((size - 2 * MARGIN) / (TILE - 2 * MARGIN))
    starts = [round(i * (size - TILE) / (count - 1)) for i in range(count)]
    cuts = [0, *((a + TILE + b) // 2 for a, b in zip(starts, starts[1:])), size]
    return [(start, cuts[i], cuts[i + 1]) for i, start in enumerate(starts)]


def water_logits(raster, net, spec):
    inputs = prepare(raster.bands, raster.valid, spec['normalization'])
    height, width = raster.dimensions
    logits = np.empty((height, width), np.float32)
    for top, y0, y1 in tile_spans(height):
        for left, x0, x1 in tile_spans(width):
            part = inputs[:, top:top + TILE, left:left + TILE]
            # Small scenes are padded with explicitly invalid pixels, never invented ones.
            tile = np.zeros((1, 3, TILE, TILE), np.float32)
            tile[0, :, :part.shape[1], :part.shape[2]] = part
            with LOCK:
                net.setInput(tile)
                output = net.forward().reshape(TILE, TILE)
                logits[y0:y1, x0:x1] = output[y0 - top:y1 - top, x0 - left:x1 - left]
    return logits


def decide(probability, raster, spec):
    """Turn calibrated probability into three states, abstaining when unsupported."""
    valid = raster.valid
    supported = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8),
                          borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    for feature, (low, high) in zip(range_features(raster.bands, valid), spec['supported_range_db']):
        supported &= (feature >= low) & (feature <= high)
    band = spec['abstention_half_width']
    water = (probability >= .5 + band) & supported
    land = (probability < .5 - band) & supported
    count, labels, stats, _ = cv2.connectedComponentsWithStats(water.astype(np.uint8), connectivity=8)
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= MINIMUM_COMPONENT
    classes = np.zeros(valid.shape, np.uint8)
    classes[land] = 1
    classes[keep[labels]] = 2
    return classes


def classify_learned(raster):
    net, spec = load_model()
    calibration = spec['calibration']
    logits = calibration['scale'] * water_logits(raster, net, spec) + calibration['offset']
    probability = 1 / (1 + np.exp(-np.clip(logits, -30, 30)))
    band = spec['abstention_half_width']
    return decide(probability, raster, spec), {
        'method': 'U-Net on VV/VH radar + calibrated abstention band + out-of-range check',
        'model_sha256': spec['onnx_sha256'],
        'water_probability_at_least': round(.5 + band, 3),
        'no_water_probability_below': round(.5 - band, 3),
        'minimum_water_component_pixels': MINIMUM_COMPONENT,
        'warning': 'Experimental. Calibrated on ten flood events, not on your scene. In evaluation it called '
                   'labeled water dry more often than the v1 screen, which abstained instead. '
                   'Do not read a no-water result as clearance.'}
