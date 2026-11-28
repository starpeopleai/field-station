"""Experimental visual satellite suggestion for a native detection crop."""
import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image


def features(image):
    gray = np.asarray(image.convert("L").resize((32, 32), Image.Resampling.BILINEAR), dtype=float) / 255
    background = np.median(np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1])))
    signal = np.maximum(gray - background, 0)
    peak = signal.max()
    weights = signal / max(signal.sum(), 1e-8)
    y, x = np.indices(gray.shape) / 31
    cx, cy = (weights * x).sum(), (weights * y).sum()
    dx, dy = x - cx, y - cy
    cov = [[(weights * dx**2).sum(), (weights * dx * dy).sum()],
           [(weights * dx * dy).sum(), (weights * dy**2).sum()]]
    return np.array([background, gray.std(), peak, *np.quantile(gray, [.1,.5,.9,.99]),
                     *np.linalg.eigvalsh(cov),
                     *[(signal > max(.015, peak * fraction)).mean() for fraction in (.25,.5,.8)],
                     np.abs(np.diff(gray, axis=0)).mean(), np.abs(np.diff(gray, axis=1)).mean()])


@lru_cache(maxsize=1)
def parameters():
    path = Path(__file__).with_name("satellite_model.json")
    return json.loads(path.read_text())


def appearance(image):
    model = parameters()
    x = (features(image) - model["mean"]) / model["scale"]
    margin = float(x @ model["weights"] + model["intercept"])
    return {"model": model["version"], "appearance_match": margin >= model["threshold"], "suggested": False, "margin": round(margin, 4)}
