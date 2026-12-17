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

def count_observations(raw):
    """Use orjson only for counts so review scores keep their original decoding."""
    if raw == '[]':
        return 0
    data = _payload(raw)
    if orjson is not None:
        try:
            return len(orjson.loads(data))
        except orjson.JSONDecodeError:
            pass  # Legacy JSON can contain values such as NaN.
    return len(json.loads(data))
