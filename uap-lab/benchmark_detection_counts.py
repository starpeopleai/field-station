"""Measure warm detection pages with different queue and manual inventory sizes."""
import hashlib
import json
import os
import random
import sqlite3
import tempfile
import tracemalloc
from contextlib import closing
from math import ceil
from pathlib import Path
from statistics import median
from time import monotonic, perf_counter_ns, process_time_ns
from unittest.mock import patch

import capture_time_filter
import detection_library
import manual_recordings
from recognition.recognition_alerts import feed_row


def fixture(root, count, detections=500):
    data = root/'lab'
    (data/'live').mkdir(parents=True)
    rows = []
    for i in range(detections):
        key = f'{i:032x}'
        (root/'notifications/outbox'/key).mkdir(parents=True)
        rows.append(feed_row(dict(id=key, created_epoch=1700000000+i//3,
                                  classification='anomalous' if i%5 == 0 else 'not_anomalous')))
    records = []
    for i in range(count):
        sid = f'20260101T120000Z-{i:06x}'
        folder = root/'sessions'/sid
        folder.mkdir(parents=True)
        records.append(dict(session_id=sid, created=i, kind='manual'))
        manifest = dict(capture_origin='manual', state='completed', started_epoch=i,
                        elapsed_seconds=30, video_playback=dict(state='completed'))
        (folder/'manifest.json').write_text(json.dumps(manifest))
        (folder/'video.mp4').touch()
    (data/'live/manual-sessions.json').write_text(json.dumps(records))
    detection_library._CACHE[str(data)] = (monotonic(), rows)
    return data


def page(data, library=detection_library):
    return library.shared_page(data, 'all', '', 100, classification='all', review_status='needs_review')


def full_listing_count(data, station):
    return manual_recordings.listing(data, station, limit=1)['total']


def benchmark_manual_pages(baseline):
    """Compare the 100-card manual recordings view against a supplied base module."""
    versions = {'baseline': baseline, 'current': manual_recordings}
    for count in (25, 500):
        with tempfile.TemporaryDirectory() as tmp:
            station = Path(tmp)
            data = fixture(station, count, detections=0)
            expected = baseline.listing(data, station)
            assert expected['total'] == count and len(expected['items']) == min(100, count)
            samples = {name: [] for name in versions}
            for trial in range(22):
                for name in (versions if trial % 2 == 0 else reversed(versions)):
                    wall, cpu = perf_counter_ns(), process_time_ns()
                    result = versions[name].listing(data, station)
                    elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
                    assert result == expected
                    if trial >= 2:
                        samples[name].append(elapsed)
            for name, module in versions.items():
                with patch.object(module, 'read', wraps=module.read) as read:
                    assert module.listing(data, station) == expected
                    print(f'{count} recordings, {name}, {read.call_count} manual inventory JSON reads/page')
                for unit, times in zip(('wall', 'CPU'), zip(*samples[name])):
                    print(f'{count} recordings, {name}, {unit} ms/page '
                          f'{median(times):.3f} ({min(times):.3f}–{max(times):.3f})')


def benchmark_views(baseline=None):
    """Time the default review page with a warm cache and current human labels."""
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CAPTURE_STATION_ROOT=tmp, XDG_RUNTIME_DIR=''):
        data = fixture(Path(tmp), 0, detections=10000)
        reviews = [dict(event_id=f'{i:032x}', reviewed_epoch=1700010000+i, human_confirmed=True,
                        label='anomalous' if i%3 == 0 else 'not_anomalous') for i in range(0, 10000, 10)]
        (data/'email-reviews').mkdir()
        (data/'email-reviews/training-manifest.json').write_text(json.dumps(dict(examples=reviews)))
        versions = {'current': detection_library}
        if baseline is not None:
            baseline._CACHE[str(data)] = detection_library._CACHE[str(data)]
            versions['baseline'] = baseline
        expected = page(data)
        assert expected['total'] == 9000 and expected['counts']['human_reviewed'] == 1000
        print('Page SHA256', hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
        samples = {name: [] for name in versions}
        for trial in range(22):
            for name in (versions if trial%2 == 0 else reversed(versions)):
                wall, cpu = perf_counter_ns(), process_time_ns()
                result = page(data, versions[name])
                elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
                assert result == expected
                if trial:
                    samples[name].append(elapsed)
        for name, values in samples.items():
            for unit, times in zip(('wall', 'CPU'), zip(*values)):
                print(f'10000 objects, {name}, {unit} ms/page '
                      f'{median(times):.3f} ({min(times):.3f}–{max(times):.3f})')


def benchmark_capture_suite(baseline=None, *, trials=20):
    benchmark_capture_times(baseline, trials=trials)
    benchmark_capture_times(baseline, dense=True, trials=trials)
    for percent in (75, 90):
        for randomized in (False, True):
            benchmark_capture_times(baseline, missing_percent=percent, random_missing=randomized, trials=trials)
    for shift in (0, 125):
        benchmark_capture_times(baseline, missing_percent=90, periodic_shift=shift, trials=trials)


def benchmark_capture_times(baseline=None, *, dense=False, missing_percent=0, random_missing=False,
                            periodic_shift=None, trials=20):
    """Compare warm date-filtered pages, including legacy queues without detection times."""
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CAPTURE_STATION_ROOT=tmp, XDG_RUNTIME_DIR=''):
        data = fixture(Path(tmp), 0, detections=10000)
        epoch = 1700000000
        if not dense and not missing_percent:
            for i, row in enumerate(detection_library._CACHE[str(data)][1]):
                row['detected_epoch'] = epoch+i/2
        reviews = [dict(event_id=f'{i:032x}', reviewed_epoch=epoch+10000+i, human_confirmed=True,
                        label='anomalous' if i%3 == 0 else 'not_anomalous', pts_seconds=2.25)
                   for i in range(0, 10000, 10)]
        (data/'email-reviews').mkdir()
        (data/'email-reviews/training-manifest.json').write_text(json.dumps(dict(examples=reviews)))
        path = data/'observation-metrics/capture-times-v3.sqlite3'
        path.parent.mkdir()
        ids = list(range(10000 if dense else 100000))
        random.Random(73).shuffle(ids)
        # Keep timestamps for the lowest IDs (the visible queue), or distribute them independently.
        timed = range(len(ids) * (100 - missing_percent) // 100)
        if periodic_shift is not None:
            # Rotate insertion order so both phases have exactly the same timed IDs.
            width = 1250 * (100 - missing_percent) // 100
            timed = {key for pos, key in enumerate(ids) if pos % 1250 < width}
            ids = ids[-periodic_shift:] + ids[:-periodic_shift]
        elif random_missing:
            timed = set(random.Random(41).sample(range(len(ids)), len(timed)))
        print(f'{len(ids)} events, {missing_percent}% missing, random={random_missing}, shift={periodic_shift}')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE events(id TEXT PRIMARY KEY, captured REAL, pts REAL, prediction TEXT)')
            db.executemany('INSERT INTO events VALUES (?, ?, 2, ?)',
                           ((f'{i:032x}', epoch+i/2 if i in timed else None, 'anomalous') for i in ids))

        def request():
            return detection_library.shared_page(data, 'all', '', 100, classification='all', review_status='all',
                                                 captured_from=epoch+1000, captured_to=epoch+1999)

        versions = {'current': capture_time_filter.filter_objects}
        if baseline is not None:
            versions['baseline'] = baseline.filter_objects
        expected = request()
        matches = [i for i in range(2000, 4000) if i in timed]
        assert expected['total'] == len(matches)
        assert expected['counts']['human_reviewed'] == sum(i%10 == 0 for i in matches)
        print('Page SHA256', hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
        samples = {name: [] for name in versions}
        for trial in range(trials+2):
            for name in (versions if trial%2 == 0 else reversed(versions)):
                with patch.object(capture_time_filter, 'filter_objects', versions[name]):
                    wall, cpu = perf_counter_ns(), process_time_ns()
                    result = request()
                    elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
                assert result == expected
                if trial >= 2:
                    samples[name].append(elapsed)
        for name, values in samples.items():
            for unit, times in zip(('wall', 'CPU'), zip(*values)):
                p95 = sorted(times)[ceil(0.95*len(times))-1]
                print(f'{name}, {unit} ms/page median {median(times):.3f}, p95 {p95:.3f} '
                      f'({min(times):.3f}–{max(times):.3f})')
            with patch.object(capture_time_filter, 'filter_objects', versions[name]):
                tracemalloc.start()
                try:
                    result = request()
                    assert result == expected
                    print(f'{name}, peak Python MiB {tracemalloc.get_traced_memory()[1]/2**20:.3f}')
                finally:
                    tracemalloc.stop()
        if baseline is not None:
            slower = sum(a[0] > b[0] for a, b in zip(samples['current'], samples['baseline']))
            print(f'Current slower in {slower}/{len(samples["current"])} paired wall trials')


def benchmark(data, count):
    methods = {'full listing': full_listing_count, 'count only': manual_recordings.count}
    samples = {name: [] for name in methods}
    expected = None
    for trial in range(16):
        for name in (methods if trial % 2 == 0 else reversed(methods)):
            with patch.object(manual_recordings, 'count', methods[name]):
                wall, cpu = perf_counter_ns(), process_time_ns()
                result = page(data)
                elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
            if expected is None:
                expected = result
                assert expected['source_counts'] == dict(manual_recordings=count, detections=500)
                assert [row['id'] for row in result['items']] == [f'{i:032x}' for i in range(499, 399, -1)]
            assert result == expected
            if trial:
                samples[name].append(elapsed)
    for name, values in samples.items():
        # Count JSON read attempts separately so instrumentation cannot skew timings.
        with patch.object(manual_recordings, 'count', methods[name]), \
             patch.object(manual_recordings, 'read', wraps=manual_recordings.read) as read:
            assert page(data) == expected
            print(f'{count} recordings, {name}, {read.call_count} manual inventory JSON reads/page')
        for unit, times in zip(('wall', 'CPU'), zip(*values)):
            print(f'{count} recordings, {name}, {unit} ms/page '
                  f'{median(times):.3f} ({min(times):.3f}–{max(times):.3f})')


if __name__ == '__main__':
    benchmark_views()
    for count in (0, 25, 250):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CAPTURE_STATION_ROOT=tmp, XDG_RUNTIME_DIR=''):
            benchmark(fixture(Path(tmp), count), count)
