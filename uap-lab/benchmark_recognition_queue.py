"""Time provisional queue summaries, optionally against a base recognition_queue.py."""
import json
import os
import random
import runpy
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch

from recognition.journal_codec import encode_observations
from recognition_queue import local_summary


def recording(lab, interval, objects):
    rng = random.Random(73)
    sid = '20261029T230000Z-abcdef'
    meta = dict(id='a'*32, sha256='b'*64, provenance=dict(session_id=sid))
    session = lab.STATION/'sessions'/sid
    video = lab.video_path(meta['id'])
    for folder in (session, video, lab.DATA/'recognition'):
        folder.mkdir(parents=True)
    frames = [dict(sequence=i, time=i*1001/60000, pts_seconds=30+i*1001/60000)
              for i in range(3600)]
    lab.save(session/'manifest.json', dict(spool_generation='run-a'))
    lab.save(session/'buffer-state.json', dict(segments=[dict(start=30, end=30+3600*1001/60000)]))
    lab.save(video/'recognition-frame-map.json', dict(source_sha256=meta['sha256'],
                                                     generation='run-a', frames=frames))

    def rows():
        for frame in frames:
            i = frame['sequence']
            observations = [] if i % interval else [
                dict(box=[100*j, 50, 16, 16], proposed_track_id=str(j),
                     shape_descriptor=[rng.randrange(256)/255 for _ in range(64)],
                     scores=dict(anomalous=.1, not_anomalous=.9), suggested_label='not_anomalous')
                for j in range(objects)]
            raw = json.dumps(observations, separators=(',', ':'))
            yield 'run-a', i, frame['pts_seconds'], 'v', encode_observations(raw)

    with closing(sqlite3.connect(lab.DATA/'recognition/results.sqlite')) as db, db:
        db.execute('CREATE TABLE frames(generation TEXT, sequence INTEGER, pts REAL, model TEXT, '
                   'observations TEXT, PRIMARY KEY(generation,sequence))')
        db.execute('CREATE INDEX frame_time ON frames(generation,pts)')
        db.executemany('INSERT INTO frames VALUES(?,?,?,?,?)', rows())
    return meta


def benchmark(lab, versions, interval, objects):
    meta = recording(lab, interval, objects)
    expected = None
    samples = {name: [] for name in versions}
    for trial in range(11):
        for name in (versions if trial % 2 == 0 else reversed(versions)):
            wall, cpu = perf_counter(), process_time()
            result = versions[name](meta)
            elapsed = (perf_counter()-wall)*1000, (process_time()-cpu)*1000
            if expected is None:
                expected = result
                assert result['processed_frames'] == 3600
                assert result['suggested_label_counts'] == {'not_anomalous': 3600//interval*objects}
            assert result == expected
            if trial:
                samples[name].append(elapsed)
    for name, pairs in samples.items():
        for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
            print(f'objects={objects}, frame interval={interval}, {name}, {unit} ms '
                  f'{median(values):.2f} ({min(values):.2f}–{max(values):.2f})')


if __name__ == '__main__':
    versions = {'current': local_summary}
    if len(sys.argv) > 1:
        versions['base'] = runpy.run_path(sys.argv[1])['local_summary']
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, UAP_LAB_DATA=tmp):
        import lab
        for interval, objects in ((120, 1), (1, 1), (1, 4)):
            root = Path(tmp)/f'{interval}-{objects}'
            with patch.object(lab, 'DATA', root/'lab'), patch.object(lab, 'STATION', root/'station'):
                benchmark(lab, versions, interval, objects)
