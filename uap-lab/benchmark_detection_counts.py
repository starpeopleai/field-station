"""Measure warm detection pages with different queue and manual inventory sizes."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from statistics import median
from time import monotonic, perf_counter_ns, process_time_ns
from unittest.mock import patch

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
