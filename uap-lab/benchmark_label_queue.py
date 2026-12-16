"""Measure the first two server-side label queue pages on a synthetic outbox."""
import hashlib
import json
import tempfile
import tracemalloc
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns

from PIL import Image
import label_queue
import queue_index


def fixture(root, count):
    data = root/'lab'
    data.mkdir()
    outbox = root/'notifications/outbox'
    outbox.mkdir(parents=True)
    for i in range(count):
        folder = outbox/f'{i:032x}'
        folder.mkdir()
        # Only the newest two pages need media. All directories participate in discovery.
        if i >= count-200:
            row = dict(id=folder.name, created_epoch=1700000000+i, classification='not_anomalous',
                       sequence=i, pts_seconds=i/60, review_only=True, native_crop='native-object.png')
            (folder/'event.json').write_text(json.dumps(row))
            (folder/'delivery.json').write_text('{"state":"suppressed"}')
            Image.new('RGB', (32, 32), 'gray').save(folder/'native-object.png')
    with closing(queue_index.connect(outbox)) as db, db:
        db.executemany('INSERT INTO entries VALUES (?,?)',
                       ((f'{i:032x}', 1700000000000000000+i//10) for i in range(count)))
    return data


def benchmark(data, count):
    cursor = ''
    for page in (1, 2):
        samples = []
        expected = label_queue.listing(data, before=cursor)
        last = count-100*page
        assert [r['id'] for r in expected['items']] == [f'{i:032x}' for i in reversed(range(last, last+100))]
        assert expected['next_cursor'] == f'd:{1700000000000000000+last//10}~{last:032x}'
        for trial in range(15):
            wall, cpu = perf_counter_ns(), process_time_ns()
            result = label_queue.listing(data, before=cursor)
            elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
            assert result == expected
            if trial:
                samples.append(elapsed)
        print('Page', page, hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
        for unit, values in zip(('wall', 'CPU'), zip(*samples)):
            print(f'{unit} median {median(values):.2f} ms ({min(values):.2f}–{max(values):.2f})')
        # Trace a separate request so allocation tracking cannot skew the timings.
        tracemalloc.start()
        result = label_queue.listing(data, before=cursor)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert result == expected
        print(f'Peak traced allocations {peak/2**20:.2f} MiB')
        cursor = expected['next_cursor']


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        count = 20000
        benchmark(fixture(Path(directory), count), count)
