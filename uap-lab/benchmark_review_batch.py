"""Time synthetic quick labels through receipt, completion and manifest publication."""
import hashlib
import io
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns

from PIL import Image

from detection_library import label_batch


def measure(payload, crop, count):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        data = root / 'lab'
        reviews = data / 'email-reviews'
        (reviews / 'examples').mkdir(parents=True)
        manifest = reviews / 'training-manifest.json'
        manifest.write_text(payload)
        items = []
        for i in range(count):
            key = f'{i:032x}'
            folder = root / 'notifications/outbox' / key
            folder.mkdir(parents=True)
            event = dict(id=key, generation='synthetic', sequence=i, pts_seconds=i/60,
                         bounds=[0, 0, 64, 64], model='test',
                         native_crop_sha256=hashlib.sha256(crop).hexdigest())
            (folder / 'event.json').write_text(json.dumps(event))
            (folder / 'native-object.png').write_bytes(crop)
            items.append(dict(id=key, request_id=f'{i+100:032x}',
                              label='anomalous' if i % 5 == 0 else 'not_anomalous'))

        start = perf_counter_ns()
        cpu = process_time_ns()
        result = label_batch(data, dict(items=items))
        cpu = (process_time_ns() - cpu) / 1e6
        elapsed = (perf_counter_ns() - start) / 1e6

        assert result['results'] == [dict(item, saved=True) for item in items]
        rows = json.loads(manifest.read_text())['examples']
        assert rows[:-count] == json.loads(payload)['examples']
        assert [(r['sample_id'], r['label']) for r in rows[-count:]] == [
            (item['id'], item['label']) for item in items]
        assert len(list((reviews / 'history').glob('*.json'))) == count
        for row in rows[-count:]:
            completion = root / 'notifications/outbox' / row['event_id'] / 'review-completion.json'
            if row['label'] == 'anomalous':
                revision = json.dumps([(row['sample_id'], row['reviewed_epoch'], False)])
                assert json.loads(completion.read_text())['annotation_revision'] == hashlib.sha256(
                    revision.encode()).hexdigest()
            else:
                assert not completion.exists()
        return elapsed, cpu


def fixture():
    output = io.BytesIO()
    Image.new('RGB', (64, 64), 'white').save(output, format='PNG')
    crop = output.getvalue()
    digest = hashlib.sha256(crop).hexdigest()
    payload = json.dumps(dict(examples=[
        dict(event_id=f'{i:032x}', sample_id=f'{i:032x}', sequence=i, pts_seconds=i/60,
             reviewed_epoch=1700000000+i, bounds=[0, 0, 64, 64], generation='synthetic',
             native_crop_sha256=digest, label='not_anomalous',
             human_confirmed=True, multiclass_ready=True, model='test')
        for i in range(1000, 11000)]))
    return payload, crop


if __name__ == '__main__':
    payload, crop = fixture()
    for count in (1, 50):
        measure(payload, crop, count)
        times = [measure(payload, crop, count) for _ in range(9)]
        for name, samples in zip(('wall', 'CPU'), zip(*times)):
            print(f'{count} labels, {name} median {median(samples):.2f} ms '
                  f'({min(samples):.2f}–{max(samples):.2f})', flush=True)
