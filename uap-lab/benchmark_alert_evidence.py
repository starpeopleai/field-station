"""Compare complete preservation passes with a supplied base alert_evidence.py."""
import hashlib
import json
import runpy
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns

from alert_evidence import preserve


def fixture(root):
    run = root/'capture-spool/run-abc'
    run.mkdir(parents=True)
    # A 12-hour journal with only the recent segments still in the spool.
    with (run/'segments-index.jsonl').open('w') as out:
        for i in range(43200):
            name = f'segment-{i:09d}.mkv'
            data = i.to_bytes(4)*16384
            if i >= 43120:
                (run/name).write_bytes(data)
            row = dict(file=name, start=float(i), end=i+1., start_epoch=1700000000+i,
                       end_epoch=1700000001+i, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            print(json.dumps(row), file=out)
    for i in range(120):
        folder = root/'notifications/outbox'/f'{i:032x}'
        folder.mkdir(parents=True)
        event = dict(generation=run.name, pts_seconds=43130+i/2)
        (folder/'event.json').write_text(json.dumps(event))


def measure(root, implementation):
    wall, cpu = perf_counter_ns(), process_time_ns()
    result = implementation(root)
    elapsed = (perf_counter_ns()-wall)/1e6, (process_time_ns()-cpu)/1e6
    assert result == dict(protected_alerts=120, linked_segments=71, errors=[])
    receipts = list((root/'notifications/outbox').glob('*/review-source.json'))
    evidence = list((root/'notifications/evidence/run-abc').iterdir())
    assert len(receipts) == 120 and len(evidence) == 71
    output = {path.relative_to(root): path.read_bytes() for path in receipts + evidence}
    for path in receipts + evidence:
        path.unlink()
    return elapsed, output


if __name__ == '__main__':
    versions = {'base': runpy.run_path(sys.argv[1])['preserve'], 'current': preserve}
    samples = {name: [] for name in versions}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixture(root)
        expected = None
        for trial in range(9):
            for name in versions if trial%2 == 0 else reversed(versions):
                elapsed, output = measure(root, versions[name])
                if expected is None:
                    expected = output
                assert output == expected
                if trial:
                    samples[name].append(elapsed)
        for name, pairs in samples.items():
            for unit, values in zip(('wall', 'CPU'), zip(*pairs)):
                print(f'{name} {unit} ms/pass {median(values):.2f} '
                      f'({min(values):.2f}–{max(values):.2f})')
