"""Measure the first two server-side label queue pages on a synthetic outbox."""
import argparse
import hashlib
import json
import runpy
import tempfile
import tracemalloc
from contextlib import closing
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns

from PIL import Image
import label_queue
import queue_index


def fixture(root, count, media_count=200):
    data = root/'lab'
    data.mkdir()
    outbox = root/'notifications/outbox'
    outbox.mkdir(parents=True)
    for i in range(count):
        folder = outbox/f'{i:032x}'
        folder.mkdir()
        # Only the newest two pages need media. All directories participate in discovery.
        if i >= count-media_count:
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


def benchmark_publication(data, versions, rows):
    """Replace the manifest after each of the first two reads of a request."""
    from unittest.mock import patch
    root = data/'email-reviews'
    manifest = root/'training-manifest.json'
    for row in rows:
        folder = root/'examples'/row['sample_id']
        folder.mkdir()
        (folder/'review.json').write_text(json.dumps(row))
    original = Path.read_text
    for trial in range(4):
        results = {}
        for name in versions if trial % 2 == 0 else reversed(versions):
            # Stage three complete versions outside the timed request.
            paths = [root/f'publication-{i}.tmp' for i in range(3)]
            for i, path in enumerate(paths):
                path.write_text(json.dumps(dict(updated_epoch=3*trial+i, examples=rows)))
            paths[0].replace(manifest)
            indexes = reviews = 0

            def read(path, *args, **kwargs):
                nonlocal indexes, reviews
                value = original(path, *args, **kwargs)
                if path == manifest:
                    indexes += 1
                    if indexes < len(paths):
                        paths[indexes].replace(manifest)
                elif path.name == 'review.json':
                    reviews += 1
                return value

            with patch.object(Path, 'read_text', read):
                start = perf_counter_ns()
                results[name] = versions[name](data)
                elapsed = (perf_counter_ns()-start)/1e6
            print(f'{name} publication {elapsed:.2f} ms, {indexes} manifest reads, {reviews} review reads')
            if name == 'current':
                assert 2 <= indexes <= 3 and reviews == 0
        assert results['current'] == results['base']


def benchmark_reviews(data, baseline, publish=False, trials=16):
    """Compare a page after manifest publication and a second page on the same version."""
    root = data/'email-reviews'
    (root/'examples').mkdir(parents=True)
    # Switch between reviewed even and odd IDs so stale pages fail comparison.
    def payload(start):
        rows = [dict(event_id=f'{i:032x}', sample_id=f'{i+20000:032x}', sequence=i,
                     pts_seconds=i/60, reviewed_epoch=1700000000+i, bounds=[1, 2, 32, 32],
                     native_crop_sha256='a'*64, label='not_anomalous', human_confirmed=True)
                for i in range(start, 20000, 2)]
        return json.dumps(dict(examples=rows))

    manifests = [payload(0), payload(1)]
    versions = {'base': baseline, 'current': label_queue.listing}
    if publish:
        return benchmark_publication(data, versions, json.loads(manifests[0])['examples'])
    samples = {(name, page): [] for name in versions for page in (1, 2)}
    for trial in range(trials+1):
        temp = root/'training-manifest.tmp'
        temp.write_text(manifests[trial % 2])
        temp.replace(root/'training-manifest.json')
        results = {}
        for name in versions if trial % 4 < 2 else reversed(versions):
            cursor = ''
            results[name] = []
            for page in (1, 2):
                wall, cpu = perf_counter_ns(), process_time_ns()
                result = versions[name](data, before=cursor)
                elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
                assert len(result['items']) == 100 and result['next_cursor']
                results[name].append(result)
                cursor = result['next_cursor']
                if trial:
                    samples[name, page].append(elapsed)
        assert results['current'] == results['base']
    for (name, page), pairs in samples.items():
        for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
            p95 = sorted(values)[ceil(.95*len(values))-1]
            print(f'{name} page {page} {unit} median {median(values):.2f} ms, p95 {p95:.2f} ms '
                  f'({min(values):.2f}–{max(values):.2f})')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', nargs='?', help='label_queue.py to compare against')
    parser.add_argument('--publish', action='store_true', help='force two replacements during each lookup')
    parser.add_argument('--pairs', type=int, default=16, help='ordinary comparison pairs after warmup')
    args = parser.parse_args()
    if args.pairs < 1 or (args.publish and not args.baseline):
        parser.error('Use a positive pair count and supply a baseline for --publish')
    with tempfile.TemporaryDirectory() as directory:
        count = 20000
        if args.baseline:
            data = fixture(Path(directory), count, media_count=400)
            benchmark_reviews(data, runpy.run_path(args.baseline)['listing'], args.publish, args.pairs)
        else:
            benchmark(fixture(Path(directory), count), count)
