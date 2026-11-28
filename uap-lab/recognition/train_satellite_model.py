"""Fit an auxiliary classifier from the station's human object identifications."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random

import numpy as np
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from satellite_model import features


def train(root):
    rows = defaultdict(list)
    for r in json.loads((root / "training-manifest.json").read_text())["examples"]:
        kind = r.get("object_type") or r.get("label")
        if not r.get("human_confirmed") or r.get("deleted") or kind not in {
            "satellite", "insect", "star", "airplane", "bird", "drone", "cloud", "balloon", "shooting_star"
        }:
            continue
        rows[kind].append(r)
    examples, seen = [], set()
    for kind, records in sorted(rows.items()):
        random.Random(17).shuffle(records)
        for r in records:
            path = root / "examples" / r.get("sample_id", r["event_id"]) / "native-object.png"
            if not path.is_file():
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest in seen or digest != r.get("native_crop_sha256"):
                continue
            with Image.open(path) as image:
                examples.append((features(image), kind, r['generation']))
            seen.add(digest)
    pos_groups = {g for _, k, g in examples if k == "satellite"}
    other_groups = sorted({g for _, _, g in examples} - pos_groups)
    random.Random(21).shuffle(other_groups)
    holdout = set(other_groups[::3])
    if len(pos_groups) > 1:
        holdout.add(sorted(pos_groups)[-1])
    training = [(x,k) for x,k,g in examples if g not in holdout]
    x = np.stack([v for v,_ in training])
    y = np.array([k == "satellite" for _,k in training])
    scaler = StandardScaler().fit(x)
    model = LogisticRegression(C=.25, class_weight="balanced", max_iter=1000).fit(scaler.transform(x),y)
    margins = model.decision_function(scaler.transform(x))
    threshold = max(0., float(np.quantile(margins[~y], .99)))
    artifact = dict(mean=scaler.mean_.tolist(),scale=scaler.scale_.tolist(),weights=model.coef_[0].tolist(),
                    intercept=float(model.intercept_[0]),threshold=threshold,
                    training_counts=dict(Counter(k for _,k in training)), satellite_training_runs=len(pos_groups-holdout))
    artifact["version"] = "satellite-crop-" + hashlib.sha256(json.dumps(artifact,sort_keys=True).encode()).hexdigest()[:12]
    test = [(v,k) for v,k,g in examples if g in holdout]
    counts = Counter()
    for v,k in test:
        selected = model.decision_function(scaler.transform([v]))[0] >= threshold
        counts[(k == "satellite",bool(selected))] += 1
    print("Training counts", artifact["training_counts"], "positive runs", artifact["satellite_training_runs"],
          "training positives suggested", int(sum(margins[y]>=threshold)),
          "held-out runs", len(holdout), "held-out (satellite, suggested) counts", dict(counts))
    return artifact


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_root",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    args.output.write_text(json.dumps(train(args.review_root),indent=2)+"\n")
