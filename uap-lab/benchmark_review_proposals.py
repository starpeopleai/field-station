"""Compare suggestion pagination by decoder, metadata reader or page implementation."""
import json
import os
import sqlite3
import tempfile
import zlib
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch

import recognition_review
from recognition.journal_codec import PREFIX, decode_observations, encode_observations


def parse_all(raw):
    if isinstance(raw, bytes) and raw.startswith(PREFIX):
        raw = zlib.decompress(raw[len(PREFIX):])
    return json.loads(raw)


def benchmark(lab, count, interval, baseline_read=None, *, escaped=False, baseline_proposals=None):
    vid = 'b'*32
    folder = lab.video_path(vid)
    folder.mkdir(parents=True)
    (lab.DATA/'recognition').mkdir()
    lab.save(folder/'video.json', dict(sha256='a'*64, width=1920, height=1080))
    frames = [dict(sequence=i, time=i*1001/60000, pts_seconds=30+i*1001/60000)
              for i in range(count)]
    frame_map = dict(source_sha256='a'*64, generation='run-a', frames=frames)
    if escaped:
        # An unrelated Unicode escape at the end forces both a full text scan
        # and recursive normalization, even though this map has no label keys.
        frame_map['note'] = 'café'
    lab.save(folder/'recognition-frame-map.json', frame_map)
    obj = dict(box=[12, 34, 16, 16], proposed_track_id='x', suggested_label='anomalous',
               scores={'anomalous': .95, 'not_anomalous': .05}, ambiguous_link=False,
               direction_change_degrees=None, shape_descriptor=[.12345]*64)
    blob = encode_observations(json.dumps([obj]))
    with closing(sqlite3.connect(lab.DATA/'recognition/results.sqlite')) as db, db:
        db.execute('CREATE TABLE frames(generation TEXT, sequence INTEGER, pts REAL, epoch REAL, '
                   'model TEXT, observations TEXT, PRIMARY KEY(generation,sequence))')
        db.executemany('INSERT INTO frames VALUES(?,?,?,?,?,?)',
                       (('run-a', i, f['pts_seconds'], 1000+f['time'], 'v', blob if i%interval == 0 else '[]')
                        for i, f in enumerate(frames)))

    current = (lab.read, decode_observations, recognition_review.proposals)
    if baseline_read is not None or baseline_proposals is not None:
        baseline = (baseline_read or lab.read, decode_observations, baseline_proposals or recognition_review.proposals)
        versions = {'baseline': baseline, 'current': current}
    else:
        versions = {'parse_all': (lab.read, parse_all, recognition_review.proposals), 'decode_observations': current}
    samples = {name: [] for name in versions}
    expected = None
    for trial in range(10):
        for name in (versions if trial%2 == 0 else reversed(versions)):
            reader, decoder, proposals = versions[name]
            counter = (lambda raw: len(parse_all(raw))) if decoder is parse_all else recognition_review.count_observations
            with patch.object(lab, 'read', reader), patch.object(recognition_review, 'decode_observations', decoder), \
                    patch.object(recognition_review, 'count_observations', counter):
                start, cpu = perf_counter(), process_time()
                page = proposals(vid, after=99)
                elapsed = (perf_counter()-start)*1000, (process_time()-cpu)*1000
            if expected is None:
                expected = page
                assert page['analyzed_frames'] == count and page['total_suggestions'] == count//interval
                assert [item['sequence'] for item in page['items']] == [i*interval for i in range(100, 200)]
            assert page == expected
            if trial:
                samples[name].append(elapsed)
    workload = f'{count} frames, 1 in {interval}' + (', Unicode fallback' if escaped else '')
    for name, pairs in samples.items():
        for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
            print(f'{workload}, {name}, {unit} ms '
                  f'{median(values):.2f} ({min(values):.2f}–{max(values):.2f})')


def main(baseline_read=None, *, baseline_proposals=None):
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, UAP_LAB_DATA=tmp):
        import lab
        for count, interval in ((36000, 120), (3600, 1)):
            with patch.object(lab, 'DATA', Path(tmp)/str(interval)):
                benchmark(lab, count, interval, baseline_read, baseline_proposals=baseline_proposals)
        if baseline_read is not None:
            with patch.object(lab, 'DATA', Path(tmp)/'escaped'):
                benchmark(lab, 36000, 120, baseline_read, escaped=True)


if __name__ == '__main__':
    main()
