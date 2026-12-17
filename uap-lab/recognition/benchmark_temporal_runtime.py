"""Measure one synthetic frame after two frames of history, with the bank loaded."""
import runpy
import sys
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
    versions = {'current': TemporalRuntime}
    if len(sys.argv) > 1:
        versions['base'] = runpy.run_path(sys.argv[1])['TemporalRuntime']
    for count, windows in [(1, 128), (16, 128), (140, 512), (140, 2048), (140, 4096)]:
        runtimes = {name: cls('synthetic') for name, cls in versions.items()}
        for runtime in runtimes.values():
            runtime.bank = np.random.default_rng(73).normal(size=(windows, len(FEATURES)))
            runtime.scale = np.ones(len(FEATURES))
            runtime.labels = ['bird', 'plane'] * (windows // 2)
            measure(runtime, count, False)
        for trace, unit in [(True, 'peak MiB'), (False, 'CPU ms')]:
            samples = {name: [] for name in versions}
            for trial in range(10):
                for name in versions if trial % 2 else reversed(versions):
                    samples[name].append(measure(runtimes[name], count, trace))
            for name, values in samples.items():
                print(f'{name}, {count} tracks, {windows} windows, {unit}: '
                      f'{median(values):.4f} ({min(values):.4f}–{max(values):.4f})')
