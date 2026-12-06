"""Publish review files atomically and release partial writes on failure."""
import json
import uuid
from contextlib import contextmanager


@contextmanager
def review_output(path):
    temporary = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
    output = temporary.open('x', encoding='utf-8')
    try:
        with output:
            yield output
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_library_cache(path, rows):
    # Keep encoder memory proportional to a batch even for a full station history.
    with review_output(path) as output:
        output.write('{"schema":1,"items":[')
        for offset in range(0, len(rows), 512):
            if offset:
                output.write(',')
            batch = json.dumps(rows[offset:offset + 512], separators=(',', ':'))
            output.write(batch[1:-1])
        output.write(']}')
