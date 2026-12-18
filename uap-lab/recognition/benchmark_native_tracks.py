"""Compare single-target tracking, splits, stable grids and moving boxes."""
import runpy
import sys
from statistics import median
from time import process_time_ns

from native_tracks import NativeTracks
from native_tracks_reference import NativeTracks as Reference


def run(tracker, frames):
    return [tracker.update(*frame) for frame in frames]


def cases():
    for side in (1, 8, 16):
        boxes = [[12 + 32*x, 12 + 32*y, 8, 8] for y in range(side) for x in range(side)]
        if side <= 8:
            yield boxes, boxes, 1000 if side == 1 else 100
        if side > 1:
            yield [[0, 0, 32*side, 32*side]], boxes, 100 if side == 8 else 25
    # A localized split on the left, with eight moving targets on the right.
    before = [[0, 0, 192, 96]] + [[960 + 80*i, 300, 8, 8] for i in range(8)]
    after = [[8 + 24*x, 8 + 24*y, 8, 8] for y in range(4) for x in range(8)]
    yield before, after + [[964 + 80*i, 300, 8, 8] for i in range(8)], 200
    # Distinct targets with several neighbors inside each tracking gate.
    for side, repeats in ((6, 100), (12, 20)):
        boxes = [[500 + 10*x, 500 + 10*y, 6, 6] for y in range(side) for x in range(side)]
        yield boxes, [[x + 2, y + 1, w, h] for x, y, w, h in boxes], repeats


def workloads():
    for mixed in (False, True):
        frames = []
        for i in range(600):
            boxes = [[100 + 2*i, 300 + i//3, 12, 8]]
            if mixed:
                if i % 60 < 5:
                    boxes = []
                elif i % 60 >= 45:
                    boxes.append([1500 - i, 700, 8, 8])
            frames.append((i, i*1001/60000, boxes))
        yield "mixed" if mixed else "single", frames, 5
    for before, after, repeats in cases():
        yield f"{len(before)} to {len(after)} boxes", [(0, 0., before), (1, 1001/60000, after)], repeats


def benchmark(baseline=None):
    versions = {"current": NativeTracks}
    if baseline is not None:
        versions["baseline"] = baseline
    for case, frames, repeats in workloads():
        reference = Reference("synthetic")
        expected = run(reference, frames)
        for cls in versions.values():
            tracker = cls("synthetic")
            assert run(tracker, frames) == expected
            assert vars(tracker) == vars(reference)
            assert list(tracker.tracks) == list(reference.tracks)

        samples = {name: [] for name in versions}
        for trial in range(10):
            for name in (versions if trial % 2 else reversed(versions)):
                cls = versions[name]
                start = process_time_ns()
                for _ in range(repeats):
                    run(cls("synthetic"), frames)
                elapsed = process_time_ns() - start
                if trial:
                    samples[name].append(elapsed / repeats / 1000)
        for name, values in samples.items():
            print(f"{case}, {name} CPU µs/{len(frames)} frames "
                  f"{median(values):.2f} ({min(values):.2f}–{max(values):.2f})")


if __name__ == "__main__":
    benchmark(runpy.run_path(sys.argv[1])["NativeTracks"] if len(sys.argv) > 1 else None)
