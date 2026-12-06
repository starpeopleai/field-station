"""Read a verified package back through the field's private restore endpoint."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

from capacity_retention import fingerprint, save


def probe(config, key, root, expected):
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('Invalid package identity')
    def request(name, headers=None):
        url = config['url'].rstrip('/') + '/v1/' + key + '/' + quote(name, safe='/')
        return urlopen(Request(url, headers={'Authorization': 'Bearer ' + config['token'], **(headers or {})}), timeout=60)
    with request('manifest.json') as response:
        unit = json.load(response)
    if fingerprint(unit) != key:
        raise ValueError('Restore manifest mismatch')
    entry = min((e for e in unit['files'] if e['bytes'] > 0), key=lambda e: e['bytes'])
    digest = hashlib.sha256()
    size = 0
    length = min(entry['bytes'], 1024 * 1024)
    start = entry['bytes'] - length
    with request(entry['path'], {'Range': f"bytes={start}-{entry['bytes']-1}"}) as response:
        if response.status != 206 or int(response.headers['Content-Length']) != length:
            raise ValueError('Archive range unsupported')
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    if size != length or digest.hexdigest() != expected:
        raise ValueError('Restore readback failed')
    if not root.is_mount() or not (root / '.field-station-volume').is_file():
        raise OSError('Field storage offline')
    receipt = dict(verified=True, fingerprint=key, member=entry['path'], offset=start, bytes=size, sha256=expected)
    save(root / 'retention/archive-handoffs' / (key + '.json'), receipt)
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('key')
    parser.add_argument('expected')
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--config', type=Path, default=Path.home()/'.config/ufo-files/archive-bridge.json')
    args = parser.parse_args()
    print(json.dumps(probe(json.loads(args.config.read_text()), args.key, args.root, args.expected)))
