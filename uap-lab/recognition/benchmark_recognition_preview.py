"""Compare traced preview allocations against a supplied recognition_preview.py."""
import runpy
import sys
import tempfile
import threading
import tracemalloc
from pathlib import Path
from statistics import median
from unittest.mock import patch

import numpy as np

from recognition_preview import RecognitionPreview


def measure(worker_type, root, frame, objects, sequence):
    worker = worker_type(root)
    idle = threading.Event()
    wait = worker.condition.wait

    def signal_idle():
        idle.set()
        wait()

    timing = dict(sequence=sequence, pts_seconds=sequence/60, received_epoch=1000+sequence/60)
    try:
        # Observe the idle worker before close() releases its stack. Include the
        # read-only input buffer, just as received from the decoder.
        with worker.condition:
            worker.condition.wait = signal_idle
            tracemalloc.start()
            image = np.frombuffer(frame.tobytes(), np.uint8).reshape(frame.shape)
            worker.submit(image, objects, timing, 'run', 'model')
            del image
        if not idle.wait(5) or worker.rendered != 1:
            raise RuntimeError(worker.status())
        with worker.condition:  # The worker has released the lock to wait for another frame.
            retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        worker.close()
        del worker.condition.wait
    return (retained, peak), (root/'preview.bin').read_bytes()


def benchmark(baseline, root):
    versions = {'base': baseline, 'current': RecognitionPreview}
    rng = np.random.default_rng(731)
    objects = [dict(suggested_label=label, box=[x, y, 40, 40], proposed_track_id=str(i))
               for i, (label, x, y) in enumerate([('bird', 600, 300), ('anomalous', 0, 0),
                                                  ('anomalous', 1880, 1040)])]
    for scene, selected in [('unmarked', objects[:1]), ('marked', objects)]:
        samples = {name: [] for name in versions}
        for trial in range(10):
            frame = rng.integers(40, 60, (720, 1280, 3), dtype=np.uint8)
            frame[300:324, 400+trial:424+trial] = 210
            bundles = []
            with patch('time.time', lambda: 1001+trial/5):
                for name in versions if trial%2 else reversed(versions):
                    sizes, bundle = measure(versions[name], root, frame, selected, trial*12)
                    bundles.append(bundle)
                    if trial:
                        samples[name].append(sizes)
            assert bundles[0] == bundles[1]
        for name, pairs in samples.items():
            for metric, values in zip(('idle', 'peak'), zip(*pairs)):
                print(f'{scene} {name} {metric} bytes '
                      f'{median(values)} ({min(values)}–{max(values)})')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        benchmark(runpy.run_path(sys.argv[1])['RecognitionPreview'], Path(tmp))
