"""Time synchronous alert publication for new objects in a synthetic RGB frame."""
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, process_time
from unittest.mock import patch

import numpy as np

from recognition.recognition_alerts import AlertOutbox


def measure(outbox, frame, observations):
    count = len(observations)
    row = dict(sequence=60, pts_seconds=1.001, received_epoch=1001.001,
               observations=observations, alert_frame=frame)
    with TemporaryDirectory() as root, patch.dict(os.environ, XDG_RUNTIME_DIR=root), \
            patch('air_traffic.attach'), patch('review_color.request'):
        box = outbox(Path(root) / 'notifications' / 'outbox')
        start, cpu = perf_counter(), process_time()
        queued = box.submit('run-test', row, range(count), [b''] * count)
        elapsed = (perf_counter() - start) * 1000, (process_time() - cpu) * 1000
        assert queued == count
        return elapsed


def benchmark(baseline=None):
    versions = {'current': AlertOutbox}
    if baseline is not None:
        versions['baseline'] = baseline
    frame = np.random.default_rng(731).integers(0, 12, (1080, 1920, 3), dtype=np.uint8)
    frame += np.uint8([40, 80, 140])
    detections = []
    for i, (x, y) in enumerate([(0, 0), (800, 400), (1904, 1068)]):
        frame[y:y+12, x:x+16] = 210
        detections.append(dict(box=[x, y, 16, 12], model='test', proposed_track_id=str(i),
                               scores={'anomalous': .1 if i == 1 else .9},
                               suggested_label='not_anomalous' if i == 1 else 'anomalous'))
    for count in (1, 2, 3):
        samples = {name: [] for name in versions}
        for trial in range(9):
            for name in (versions if trial % 2 else reversed(versions)):
                elapsed = measure(versions[name], frame, detections[:count])
                if trial:  # Warm up both paths before collecting alternating pairs.
                    samples[name].append(elapsed)
        for name, pairs in samples.items():
            for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
                print(f'{name}, {count} alerts, {unit} ms: '
                      f'{median(values):.1f} ({min(values):.1f}–{max(values):.1f})')


if __name__ == '__main__':
    benchmark()
