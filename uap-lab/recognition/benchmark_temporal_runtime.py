"""Measure one synthetic frame after two frames of history, with the bank loaded."""
from statistics import median
from time import process_time_ns
import tracemalloc

import numpy as np
from temporal_model import FEATURES
from temporal_runtime import TemporalRuntime


def measure(runtime, count, trace):
    tracks = {i: {} for i in range(count)}

    def observations(frame):
        return [dict(proposed_track_id=i, box=[10*i + frame*(i%4), 100, 8, 8],
                     shape_descriptor=[frame/10]*64) for i in tracks]

    for frame in range(2):
        runtime.observe_many(observations(frame), tracks, frame/60, 1920, 1080)
    rows = observations(2)
    if trace:
        tracemalloc.start()
    start = process_time_ns()
    runtime.observe_many(rows, tracks, 2/60, 1920, 1080)
    elapsed = process_time_ns() - start
    if trace:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return peak / 2**20
    return elapsed / 1e6


if __name__ == '__main__':
    for count, windows in [(16, 128), (140, 512), (140, 2048), (140, 4096)]:
        runtime = TemporalRuntime('synthetic')
        runtime.bank = np.random.default_rng(73).normal(size=(windows, len(FEATURES)))
        runtime.scale = np.ones(len(FEATURES))
        runtime.labels = ['bird', 'plane'] * (windows // 2)
        measure(runtime, count, False)
        for trace, unit in [(True, 'peak MiB'), (False, 'CPU ms')]:
            values = [measure(runtime, count, trace) for _ in range(9)]
            print(f'{count} tracks, {windows} windows, {unit}: '
                  f'{median(values):.4f} ({min(values):.4f}–{max(values):.4f})')
