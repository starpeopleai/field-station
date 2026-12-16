"""Measure complete recognition rollovers on identical synthetic database copies."""
import shutil
import tempfile
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch

import recognition_store as store


def grouped_ends(db):
    rows = db.execute('SELECT generation,min(sequence),max(sequence),min(pts),max(pts) '
                      'FROM frames GROUP BY generation')
    return [(gen, last) for gen, first, last, start, end in rows]


def populate(path):
    observation = dict(box=[12, 34, 16, 16], suggested_label='anomalous',
                       proposed_track_id='object-1', shape_descriptor=[0.12345]*64)
    payload = store.encode_observations(store.encode([observation]))
    with closing(store.RecognitionStore(path)) as writer:
        for i, generation in enumerate(('run-a', 'run-b', 'run-c')):
            rows = ((generation, n, n*1001/60000, 10000+i*1300+n*1001/60000,
                     'model', payload if n%120 == 0 else '[]') for n in range(72000))
            writer.db.executemany('INSERT INTO frames VALUES(?,?,?,?,?,?)', rows)
        writer.commit(dict(generation='run-c', last_sequence=71999), None)


def measure(source, lookup):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'results.sqlite'
        shutil.copyfile(source, path)
        with closing(store.RecognitionStore(path)) as writer:
            writer.partition_bytes = 1
            with patch.object(store, '_generation_ends', lookup):
                start, cpu = perf_counter(), process_time()
                writer.rotate()
                elapsed = (perf_counter()-start)*1000, (process_time()-cpu)*1000
            assert writer.db.execute('SELECT count(*) FROM frames').fetchone() == (0,)
            assert list(writer.db.execute('SELECT * FROM archived_ranges ORDER BY generation')) == [
                ('run-a', 71999), ('run-b', 71999), ('run-c', 71999)]
        return elapsed


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)/'source.sqlite'
        populate(source)
        samples = {grouped_ends: [], store._generation_ends: []}
        for trial in range(9):
            for lookup in samples if trial%2 == 0 else reversed(samples):
                elapsed = measure(source, lookup)
                if trial:
                    samples[lookup].append(elapsed)
        for lookup, pairs in samples.items():
            for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
                print(f'{lookup.__name__} {unit} ms {median(values):.2f} '
                      f'({min(values):.2f}–{max(values):.2f})')
