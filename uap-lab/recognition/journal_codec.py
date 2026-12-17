"""Lossless observation payloads; legacy text journals remain readable."""
import json,zlib
try:
    import orjson
except ImportError:
    orjson = None

PREFIX=b'FSJ1'

def encode_observations(raw):
    data=raw.encode('utf-8') if isinstance(raw,str) else raw
    if len(data)<512:return raw
    compressed=PREFIX+zlib.compress(data,1)
    return compressed if len(compressed)<len(data)*0.875 else raw

def _payload(raw):
    if isinstance(raw,bytes) and raw.startswith(PREFIX):
        return zlib.decompress(raw[len(PREFIX):])
    return raw

def decode_observations(raw):
    # The writer stores frames without proposals as this exact SQLite text.
    if raw == '[]':
        return []
    return json.loads(_payload(raw))

def _summary_rows(data):
    """Only counts and label strings use this parser. Review scores keep json.loads."""
    if orjson is not None:
        try:
            return orjson.loads(data)
        except orjson.JSONDecodeError:
            pass  # Legacy JSON can contain values such as NaN.
    return json.loads(data)

def count_observations(raw):
    if raw == '[]':
        return 0
    return len(_summary_rows(_payload(raw)))

def suggested_labels(raw):
    labels = []
    if raw == '[]':
        return labels
    data = _payload(raw)
    for row in _summary_rows(data):
        label = row['suggested_label']
        if not isinstance(label, str):
            # Preserve the standard decoder's numeric precision for nonstandard labels.
            return [r['suggested_label'] for r in json.loads(data)]
        labels.append(label)
    return labels
