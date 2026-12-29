"""Flood model v3: a U-Net that compares monsoon and dry-season radar, executed by OpenCV DNN.

Trained by scripts/train_flood_model.py on this project's own dataset of India and Bangladesh. See
docs/WATERTRACE_FLOOD_MODEL.md for how it was tested.
"""
from functools import lru_cache
import hashlib
import json

import cv2
import numpy as np

from watertrace.detector import LOCK, MODELS, TILE, ModelUnavailable, tile_spans

POLICY = 'flood-unet-v3'
NOT_SEEN, WATER, UNKNOWN = 0, 1, 255  # "Not seen" is never the same as dry.


def prepare(images, normalization):
    """Network input. For each image: scaled VV, scaled VH, and where both were measured. Shared with training."""
    layers = []
    for bands in images:
        valid = np.isfinite(bands).all(0)
        for band, stats in zip(bands, normalization):
            scaled = (np.clip(band, stats['low'], stats['high']) - stats['mean']) / stats['std']
            layers.append(np.where(valid, scaled, 0))
        layers.append(valid)
    return np.stack(layers).astype(np.float32)


@lru_cache(maxsize=1)
def load_model():
    """Load weights only if they match the digest recorded beside them."""
    try:
        spec = json.loads((MODELS / f'{POLICY}.json').read_text(encoding='utf-8'))
        raw = (MODELS / f'{POLICY}.onnx').read_bytes()
    except (OSError, ValueError):
        raise ModelUnavailable('Flood model files are missing or unreadable.') from None
    if hashlib.sha256(raw).hexdigest() != spec['onnx_sha256']:
        raise ModelUnavailable('Flood model weights do not match their recorded digest.')
    return cv2.dnn.readNetFromONNX(np.frombuffer(raw, np.uint8)), spec


def water_map(during, before):
    """Mark open water on 20 m VV/VH decibel images of the same place and satellite track."""
    net, spec = load_model()
    inputs = prepare([during, before][:spec['images']], spec['normalization'])
    height, width = during.shape[1:]
    result = np.empty((height, width), np.uint8)
    for top, y0, y1 in tile_spans(height):
        for left, x0, x1 in tile_spans(width):
            part = inputs[:, top:top + TILE, left:left + TILE]
            tile = np.zeros((1, len(inputs), TILE, TILE), np.float32)
            tile[0, :, :part.shape[1], :part.shape[2]] = part
            with LOCK:
                net.setInput(tile)
                logits = net.forward().reshape(TILE, TILE)
                result[y0:y1, x0:x1] = (logits >= spec['water_logit'])[y0 - top:y1 - top, x0 - left:x1 - left]
    result[~np.isfinite(during).all(0)] = UNKNOWN
    return result
