"""Compare idle writer allocations against a supplied recognition_store.py."""
import runpy
import sys
import tempfile
import tracemalloc
from contextlib import closing
from pathlib import Path
from statistics import median

import numpy as np

from recognition_store import AsyncRecognitionStore, RecognitionStore


def measure(writer_type, pixels, rows):
    state = dict(generation='run', last_sequence=rows[-1]['sequence'],
                 last_pts=rows[-1]['pts_seconds'])
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / 'results.sqlite'
        with closing(writer_type(path)) as writer:
            writer.load()
            for row in rows:
                writer.add('run', row, 'model')
            writer.pending.join()
            # Exclude the detector's live background and all input fixtures.
            tracemalloc.start()
            try:
                committed = writer.commit(state, pixels).result(timeout=10)
                assert committed == state
                writer.pending.join()
                idle = tracemalloc.get_traced_memory()[0]
                writer.add('run', dict(sequence=len(rows), pts_seconds=len(rows)*1001/60000,
                                       received_epoch=1002, observations=[]), 'model')
                writer.pending.join()
                resumed = tracemalloc.get_traced_memory()[0]
            finally:
                tracemalloc.stop()
        with closing(RecognitionStore(path)) as recovered:
            saved, restored = recovered.load()
            assert saved == dict(state, background_shape=list(pixels.shape), background_encoding='zlib')
            np.testing.assert_array_equal(restored, pixels)
            # The frame following the checkpoint must roll back on close.
            actual = recovered.db.execute('SELECT * FROM frames ORDER BY sequence').fetchall()
            assert actual == [('run', r['sequence'], r['pts_seconds'], r['received_epoch'],
                               'model', '[]') for r in rows]
    return idle, resumed


if __name__ == '__main__':
    versions = {'base': runpy.run_path(sys.argv[1])['AsyncRecognitionStore'],
                'current': AsyncRecognitionStore}
    pixels = np.random.default_rng(731).integers(140, 170, (1080, 1920)).astype(np.float32)
    rows = [dict(sequence=i, pts_seconds=i*1001/60000, received_epoch=1000+i*1001/60000,
                 observations=[]) for i in range(60)]
    samples = {name: [] for name in versions}
    for trial in range(11):
        for name in versions if trial % 2 else reversed(versions):
            sizes = measure(versions[name], pixels, rows)
            if trial:
                samples[name].append(sizes)
    for name, pairs in samples.items():
        for stage, values in zip(('idle', 'after next frame'), zip(*pairs)):
            print(f'{name} {stage} traced bytes {median(values):.0f} ({min(values)}–{max(values)})')
