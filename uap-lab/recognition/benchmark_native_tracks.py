"""Compare tracking splits, stable grids and closely spaced moving boxes."""
from statistics import median
from time import process_time_ns

from native_tracks import NativeTracks
from native_tracks_reference import NativeTracks as Reference


def run(tracker, before, after):
    first = tracker.update(0, 0., before)
    second = tracker.update(1, 1001/60000, after)
    return first, second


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


def benchmark(baseline=None):
    versions = {"current": NativeTracks}
    if baseline is not None:
        versions["baseline"] = baseline
    for before, boxes, repeats in cases():
        reference = Reference("synthetic")
        expected = run(reference, before, boxes)
        for cls in versions.values():
            tracker = cls("synthetic")
            assert run(tracker, before, boxes) == expected
            assert vars(tracker) == vars(reference)
            assert list(tracker.tracks) == list(reference.tracks)

        samples = {name: [] for name in versions}
        for trial in range(10):
            for name in (versions if trial % 2 else reversed(versions)):
                cls = versions[name]
                start = process_time_ns()
                for _ in range(repeats):
                    run(cls("synthetic"), before, boxes)
                elapsed = process_time_ns() - start
                if trial:
                    samples[name].append(elapsed / repeats / 1000)
        for name, values in samples.items():
            print(f"{len(before)} to {len(boxes)} boxes, {name} CPU µs/two frames "
                  f"{median(values):.2f} ({min(values):.2f}–{max(values):.2f})")


if __name__ == "__main__":
    benchmark()
