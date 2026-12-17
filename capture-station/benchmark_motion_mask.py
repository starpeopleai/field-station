"""Compare preview motion masks with a supplied motion_trigger.py on synthetic frames."""
import runpy
import sys
from statistics import median
from time import process_time_ns

import numpy as np

from motion_trigger import changed_regions, motion_mask


def frames(reference, scene):
    rng = np.random.default_rng(731)
    for i in range(24):
        if scene == 'pan':
            yield np.roll(reference, i+1, axis=1)
            continue
        # A uniform exposure shift with small independent fluctuations.
        frame = reference + rng.integers(1, 10, reference.shape, dtype=np.uint8)
        if scene != 'quiet':
            x, y = 300 + 5*i, 120 + i
            frame[y:y+4, x:x+18] = 20
            if scene == 'spread':
                frame[955:961, 1900-x:1912-x] = 240
        yield frame


def benchmark(baseline):
    reference = np.random.default_rng(47).integers(60, 190, (1080, 1920), dtype=np.uint8)
    region = np.ones(reference.shape, dtype=bool)
    versions = {'base': baseline, 'current': motion_mask}
    for scene in ('quiet', 'single', 'spread', 'pan'):
        batch = list(frames(reference, scene))
        for frame in batch:
            expected = baseline(reference, frame, 18, region)
            actual = motion_mask(reference, frame, 18, region)
            np.testing.assert_array_equal(actual, expected, strict=True)
            if scene != 'pan':
                assert changed_regions(actual) == changed_regions(expected)

        samples = {name: [] for name in versions}
        for trial in range(10):
            for name in (versions if trial % 2 else reversed(versions)):
                detect = versions[name]
                start = process_time_ns()
                for frame in batch:
                    detect(reference, frame, 18, region)
                samples[name].append((process_time_ns()-start) / len(batch) / 1e6)
        for name, times in samples.items():
            print(f'{scene} {name} CPU ms/frame {median(times):.3f} '
                  f'({min(times):.3f}–{max(times):.3f})')


if __name__ == '__main__':
    benchmark(runpy.run_path(sys.argv[1])['motion_mask'])
