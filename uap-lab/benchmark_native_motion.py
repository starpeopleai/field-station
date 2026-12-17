"""Compare NativeMotion.update with a supplied baseline on synthetic 1080p frames."""
import random
import runpy
import sys
import tracemalloc
from statistics import median
from time import perf_counter_ns, process_time_ns

import cv2
import numpy as np

from native_motion import NativeMotion


def sequence(base, offsets, *, exposure=False, band_delta=0, sparse=False):
    for i in range(60):
        if exposure:
            # Exercise the full exposure count on every frame.
            frame = base + 20 if i % 2 else base - 20
        else:
            frame = base.copy()
        if band_delta:
            # Broad changes separated by 100 quiet rows can leave only
            # two thin edges, or just the moving targets, after filtering.
            frame[:490] = frame[-490:] = 120 + (band_delta if i % 2 else -band_delta)
            if band_delta == 12:
                for y in (440, 640):
                    cv2.circle(frame, (450 + 3*i, y), 12, 50, -1)
        if sparse:
            # Keep both columns in one label pass, with a wide empty gap.
            for x, y in ((20, 20), (20, 1000), (1820, 500)):
                cv2.circle(frame, (x + i, y + i), 12, 50, -1)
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


def benchmark(baseline, scenes=()):
    cv2.setNumThreads(2)
    textured = np.random.default_rng(731).integers(157, 164, (1080, 1920), dtype=np.uint8)
    bands = {'band_edges': 20, 'band_targets': 12}
    versions = {'baseline': baseline, 'current': NativeMotion}
    # Exercise a five-column saving and two near-full odd widths after padding.
    grids = {'exposure_grid': (range(0, 1920, 61), 50),
             'exposure_1795': (range(2, 1772, 61), 25),
             'exposure_1797': (range(4, 1774, 61), 25)}
    order = [False, True] * 10
    random.Random(731).shuffle(order)
    for scene, offsets in [('single', [(0, 0)]), ('nearby', [(0, 0), (65, 0)]),
                           ('spread', [(0, 0), (1100, 500)]),
                           ('spread_three', [(-325, -210), (150, 540), (1090, 50)]),
                           ('spread_four', [(-325, -210), (150, 540), (890, 580), (1210, -90)]),
                           ('interleaved', [(0, 0), (1100, 100), (50, 500)]),
                           ('sparse', []),
                           ('cross_x', [(-280, -210), (445, -130), (1170, 550)]),
                           ('cross_y', [(70, -260), (530, 190), (150, 640)]),
                           ('cross_both', [(-280, -260), (445, 190), (1170, 640)]),
                           ('quiet', []),
                           ('exposure', []), ('exposure_target', [(0, 0)]),
                           *((name, []) for name in bands),
                           *((name, [(0, 0)]) for name in grids)]:
        if scenes and scene not in scenes:
            continue
        base = np.full_like(textured, 120) if scene in bands else textured
        exposure = scene.startswith('exposure')
        frames = list(sequence(base, offsets, exposure=exposure, band_delta=bands.get(scene, 0),
                               sparse=scene == 'sparse'))
        if scene in grids:
            columns, value = grids[scene]
            rows = range(0, 1080, 53)
            targets = len(columns) * len(rows)
            for frame, _ in frames:
                for y in rows:
                    for x in columns:
                        frame[y:y+10, x:x+10] = value
        before, after = baseline(), NativeMotion()
        for frame, pts in [(base, 0), *frames]:
            expected = before.update(frame, pts)
            assert expected == after.update(frame, pts)
            if scene in bands and pts:
                assert expected[1]['global_change'] == (scene == 'band_edges')
                assert len(expected[0]) == 2
            if exposure and pts:
                assert expected[1]['global_change']
                if scene in grids:
                    # The moving target can join two grid targets.
                    assert targets - 1 <= len(expected[0]) <= targets + 1
                else:
                    assert len(expected[0]) == len(offsets)
            assert before.last_pts == after.last_pts == pts
            np.testing.assert_array_equal(before.background, after.background)

        samples = {name: [] for name in versions}
        # Discard one warm-up pair, then balance which detector runs first.
        for trial, reverse in enumerate([False, *order]):
            for name in (reversed(versions) if reverse else versions):
                detector = versions[name]()
                detector.update(base, 0)
                wall = []
                cpu = process_time_ns()
                for frame, pts in frames:
                    start = perf_counter_ns()
                    detector.update(frame, pts)
                    wall.append((perf_counter_ns() - start) / 1e6)
                elapsed = (process_time_ns() - cpu) / len(frames) / 1e6
                if trial:
                    samples[name].append((elapsed, wall))
        for name, pairs in samples.items():
            cpu, wall = zip(*pairs)
            for clock, ms in [('CPU', cpu), ('wall', np.mean(wall, axis=1))]:
                print(f'{scene} {name} {clock} ms/frame '
                      f'{median(ms):.3f} ({min(ms):.3f}–{max(ms):.3f})')
            print(f'{scene} {name} wall p99 {np.percentile(wall, 99):.3f} ms, '
                  f'{np.count_nonzero(np.asarray(wall) > 1001/60)} frames over budget')
        slower = sum(new > old * 1.05 for (old, _), (new, _) in
                     zip(samples['baseline'], samples['current']))
        print(f'{scene} CPU >5% slower in {slower}/{len(order)} pairs')
        peaks = {name: [] for name in versions}
        for trial in range(4):
            for name in (versions if trial % 2 else reversed(versions)):
                peaks[name].append(peak_bytes(versions[name](), base, frames))
        for name, values in peaks.items():
            print(f'{scene} {name} peak traced bytes '
                  f'{median(values):.0f} ({min(values)}–{max(values)})')


if __name__ == '__main__':
    benchmark(runpy.run_path(sys.argv[1])['NativeMotion'], sys.argv[2:])
