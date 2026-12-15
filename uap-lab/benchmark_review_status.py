"""Measure server-side reconciliation of one synthetic detection page."""
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from label_queue import review_status


def benchmark(data):
    root = data / 'email-reviews'
    manifest = root / 'training-manifest.json'
    records = [dict(event_id=f'{i:032x}', sample_id=f'{i+20000:032x}', sequence=i,
                    pts_seconds=i/60, reviewed_epoch=1700000000+i, bounds=[1, 2, 32, 32],
                    native_crop_sha256='a'*64, label='not_anomalous', human_confirmed=True)
               for i in range(10000)]
    # Only ten of the hundred displayed events have saved samples.
    items = [dict(kind='detection', id=f'{i:032x}') for i in range(9990, 10090)]
    for row in records[-10:]:
        folder = root / 'examples' / row['sample_id']
        folder.mkdir(parents=True)
        (folder / 'review.json').write_text(json.dumps(row))
    expected = dict(reviewed=items[:10], acknowledged=[],
                    confirmed=[dict(item, label='not_anomalous') for item in items[:10]])
    payload = json.dumps(dict(examples=records))
    timings = {'after replacement': [], 'repeat poll': []}
    for trial in range(10):
        temp = manifest.with_suffix('.tmp')
        temp.write_text(payload)
        temp.replace(manifest)
        for samples in timings.values():
            start = perf_counter_ns()
            result = review_status(data, items)
            elapsed = (perf_counter_ns() - start) / 1e6
            assert result == expected
            if trial:  # Discard the first pair, including initial lease creation.
                samples.append(elapsed)
    for name, samples in timings.items():
        print(f'{name} median {median(samples):.2f} ms ({min(samples):.2f}–{max(samples):.2f})')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        benchmark(Path(directory))
