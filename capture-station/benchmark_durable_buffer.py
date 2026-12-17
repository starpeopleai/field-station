"""Compare durable segment ingestion with a supplied base rolling_buffer.py."""
import hashlib
import json
import os
from pathlib import Path
import runpy
from statistics import median
import sys
import tempfile
import threading
from time import perf_counter_ns, process_time_ns
import tracemalloc
from unittest.mock import patch

from rolling_buffer import RollingBuffer


def measure(buffer_type, root, source, expected, trace):
    stop = threading.Event()
    stop.set()  # Drive one completed segment at a time without a background poll.
    buffer = buffer_type(root, stop, root=root/'spool')
    buffer.worker.join()
    run = buffer.new_run()
    os.link(source, run/source.name)
    (run/'segments.csv').write_text(f'{source.name},0,1\n')
    if trace:
        tracemalloc.start()
    try:
        wall, cpu = perf_counter_ns(), process_time_ns()
        buffer.ingest()
        elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
        if trace:
            elapsed = (tracemalloc.get_traced_memory()[1],)
    finally:
        if trace:
            tracemalloc.stop()
    assert buffer.segments == [expected]
    assert json.loads((run/'segments-index.jsonl').read_text()) == expected
    assert json.loads((run/(source.name+'.json')).read_text()) == expected
    return elapsed


def benchmark(root, baseline):
    # One second at the 60 Mbit/s capture setting. Reuse a flushed input so
    # both paths see the same bytes and modification time on warm storage.
    source = root/'segment-000000000.mkv'
    data = (bytes(range(256))*30000)[:7_500_000]
    with source.open('wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    end = source.stat().st_mtime
    expected = dict(file=source.name, start=0., end=1., start_epoch=end-1,
                    end_epoch=end, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    versions = {'base': baseline, 'current': RollingBuffer}
    for trace, units in [(False, ('wall ms', 'CPU ms')), (True, ('peak traced bytes',))]:
        results = {name: [] for name in versions}
        for trial in range(21):
            for name in versions if trial % 2 else reversed(versions):
                sample = measure(versions[name], root, source, expected, trace)
                if trial:
                    results[name].append(sample)
        for name, samples in results.items():
            for unit, values in zip(units, zip(*samples)):
                print(f'{name} {unit} per segment {median(values):.3f} '
                      f'({min(values):.3f}–{max(values):.3f})')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CAPTURE_DURABLE_SPOOL='1'):
        benchmark(Path(tmp), runpy.run_path(sys.argv[1])['RollingBuffer'])
