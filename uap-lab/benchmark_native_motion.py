"""Compare NativeMotion.update with a supplied baseline on synthetic 1080p frames."""
import runpy
import sys
import tracemalloc
from statistics import median
from time import perf_counter_ns, process_time_ns

import cv2
import numpy as np

from native_motion import NativeMotion


def sequence(base, offsets, *, exposure=False):
    for i in range(60):
        if exposure:
            # Exercise the full exposure count on every frame.
            frame = base + 20 if i % 2 else base - 20
        else:
            frame = base.copy()
        for dx, dy in offsets:
            cv2.circle(frame, (450 + 3*i + dx, 330 + i + dy), 12, 50, -1)
        yield frame, (i + 1) * 1001 / 60000


def peak_bytes(detector, base, frames):
    # Exclude fixtures and initial background. Trace separately from timing.
    detector.update(base, 0)
    tracemalloc.start()
    try:
        for frame, pts in frames:
            detector.update(frame, pts)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def benchmark(baseline):
    cv2.setNumThreads(2)
    base = np.random.default_rng(731).integers(157, 164, (1080, 1920), dtype=np.uint8)
    versions = {'baseline': baseline, 'current': NativeMotion}
    for scene, offsets in [('single', [(0, 0)]), ('nearby', [(0, 0), (65, 0)]),
                           ('spread', [(0, 0), (1100, 500)]),
                           ('interleaved', [(0, 0), (1100, 100), (50, 500)]),
                           ('quiet', []),
                           ('exposure', []), ('exposure_target', [(0, 0)]),
                           ('exposure_grid', [(0, 0)])]:
        exposure = scene in ('exposure', 'exposure_target', 'exposure_grid')
        frames = list(sequence(base, offsets, exposure=exposure))
        if scene == 'exposure_grid':
            # Dense detail leaves only five columns to trim after padding.
            for frame, _ in frames:
                for y in range(0, 1080, 53):
                    for x in range(0, 1920, 61):
                        frame[y:y+10, x:x+10] = 50
        before, after = baseline(), NativeMotion()
        for frame, pts in [(base, 0), *frames]:
            expected = before.update(frame, pts)
            assert expected == after.update(frame, pts)
            if exposure and pts:
                assert expected[1]['global_change']
                if scene == 'exposure_grid':
                    # The moving target can join two of the 32 x 21 grid targets.
                    assert 671 <= len(expected[0]) <= 673
                else:
                    assert len(expected[0]) == len(offsets)
            assert before.last_pts == after.last_pts == pts
            np.testing.assert_array_equal(before.background, after.background)

        samples = {name: [] for name in versions}
        for trial in range(10):
            for name in (versions if trial % 2 else reversed(versions)):
                detector = versions[name]()
                detector.update(base, 0)
                cpu, wall = process_time_ns(), perf_counter_ns()
                for frame, pts in frames:
                    detector.update(frame, pts)
                elapsed = process_time_ns() - cpu, perf_counter_ns() - wall
                if trial:
                    samples[name].append(elapsed)
        for name, pairs in samples.items():
            for clock, values in zip(('CPU', 'wall'), zip(*pairs)):
                ms = [v / len(frames) / 1e6 for v in values]
                print(f'{scene} {name} {clock} ms/frame '
                      f'{median(ms):.3f} ({min(ms):.3f}–{max(ms):.3f})')
        peaks = {name: [] for name in versions}
        for trial in range(4):
            for name in (versions if trial % 2 else reversed(versions)):
                peaks[name].append(peak_bytes(versions[name](), base, frames))
        for name, values in peaks.items():
            print(f'{scene} {name} peak traced bytes '
                  f'{median(values):.0f} ({min(values)}–{max(values)})')


if __name__ == '__main__':
    benchmark(runpy.run_path(sys.argv[1])['NativeMotion'])
