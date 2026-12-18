"""Measure fresh recognition startup through the first poll of the processing loop."""
from contextlib import nullcontext
import json
from pathlib import Path
import runpy
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch

from recognition_service import run


def fixture(root):
    folder = root/'spool/run-test'
    folder.mkdir(parents=True)
    (folder.parent/'active.json').write_text('{"generation":"run-test"}')
    (root/'policy.json').write_text('{"version":"test"}')
    with (folder/'segments-index.jsonl').open('w') as index:
        for i in range(86400):
            row = dict(file=f'segment-{i:09d}.mkv', start=float(i), end=i+1.,
                       start_epoch=1700000000.+i, end_epoch=1700000001.+i,
                       bytes=7500000, sha256='a'*64)
            print(json.dumps(row), file=index)
        index.write('{"file":')  # Capture is still appending the next entry.
    return dict(spool=folder.parent, policy=root/'policy.json', worker='', model='')


def measure(service, config, output, choice, trace):
    checkpoints = []

    def commit(state, background):
        checkpoints.append(dict(state))
        return SimpleNamespace(result=lambda: None)

    def stop():
        nonlocal sample
        if trace:
            sample = tracemalloc.get_traced_memory()
        else:
            sample = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
        return True

    # Exclude SQLite and external workers. Sample while run() still owns its locals.
    store = SimpleNamespace(load=lambda: (None, None), commit=commit, close=lambda: None)
    sample = None
    with patch.dict(service.__globals__, RecognitionStore=lambda path: store,
                    CropClassifier=lambda *args: nullcontext(), StreamDecoder=nullcontext):
        if trace:
            tracemalloc.start()
        try:
            wall, cpu = perf_counter_ns(), process_time_ns()
            service(config, output, SimpleNamespace(is_set=stop), start_segment=choice, stop_segment=86400)
        finally:
            if trace:
                tracemalloc.stop()
    assert sample and checkpoints[0]['coverage_start_pts'] == (0 if choice is None else choice % 86400)
    return sample, checkpoints


def benchmark(root, base):
    config = fixture(root)
    versions = {'base': base, 'current': run}
    for choice in (None, 80000, -1):
        expected = None
        for trace, units in [(False, ('wall ms', 'CPU ms')), (True, ('retained bytes', 'peak bytes'))]:
            samples = {name: [] for name in versions}
            for trial in range(9):
                for name in versions if trial % 2 else reversed(versions):
                    sample, states = measure(versions[name], config, root/'data/recognition', choice, trace)
                    if expected is None:
                        expected = states
                    assert states == expected
                    if trial:
                        samples[name].append(sample)
            for name, pairs in samples.items():
                for unit, values in zip(units, zip(*pairs)):
                    print(f'start={choice} {name} {unit} {median(values):.3f} '
                          f'({min(values):.3f}–{max(values):.3f})')


if __name__ == '__main__':
    with TemporaryDirectory() as tmp:
        benchmark(Path(tmp), runpy.run_path(sys.argv[1])['run'])
