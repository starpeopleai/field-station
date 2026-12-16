"""Measure sustained-motion updates on shuffled native-frame observations."""
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import process_time_ns

from sustained_motion import SustainedMotion


def frames(count, tracks):
    rng = Random(731)
    for seq in range(120):
        pts = seq * 1001 / 60000
        observations = [
            dict(box=[36 + 96*(i%20) + rng.randint(-3, 3),
                      60 + 130*(i//20) + rng.randint(-3, 3), 12, 9],
                 suggested_label='anomalous' if i < tracks else 'not_anomalous')
            for i in range(count)]
        rng.shuffle(observations)
        yield dict(sequence=seq, pts_seconds=pts, received_epoch=1000+pts,
                   observations=observations)


def benchmark(baseline=None):
    versions = {'current': SustainedMotion}
    if baseline is not None:
        versions['baseline'] = baseline
    for count, tracks in ((4, 2), (32, 8), (128, 16), (128, 64)):
        rows = list(frames(count, tracks))
        with TemporaryDirectory() as root:
            # Check ordered state on every frame outside the timed runs.
            recorders = [cls(root) for cls in versions.values()]
            for row in rows:
                for recorder in recorders:
                    recorder.update('run-test', row, 'model')
                    assert recorder.event is None and len(recorder.tracks) == tracks
                assert recorders[0].tracks == recorders[-1].tracks
            samples = {name: [] for name in versions}
            for trial in range(10):
                for name in (versions if trial % 2 else reversed(versions)):
                    recorder = versions[name](root)
                    start = process_time_ns()
                    for row in rows:
                        recorder.update('run-test', row, 'model')
                    samples[name].append((process_time_ns()-start)/1000/len(rows))
            for name, values in samples.items():
                print(f'{count} observations, {tracks} tracks, {name} CPU µs/frame '
                      f'{median(values):.2f} ({min(values):.2f}–{max(values):.2f})')


if __name__ == '__main__':
    benchmark()
