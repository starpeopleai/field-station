"""Restore one indexed HQ archive member, publishing only a complete verified copy."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

from capacity_retention import fingerprint


def restore(config, key, name, output):
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('Invalid archive identity')
    if os.path.lexists(output):
        raise FileExistsError(output)
    def fetch(member):
        url=config['url'].rstrip('/')+'/v1/'+key+'/'+quote(member,safe='/')
        return urlopen(Request(url,headers={'Authorization':'Bearer '+config['token']}),timeout=60)
    with fetch('manifest.json') as response:
        unit=json.load(response)
    if fingerprint(unit)!=key:
        raise ValueError('Archive identity mismatch')
    entry=next((e for e in unit['files'] if e['path']==name),None)
    if entry is None:
        raise FileNotFoundError(name)
    if shutil.disk_usage(output.parent).free < entry['bytes']:
        raise OSError('Insufficient space for restored member')
    digest=hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=output.parent,prefix='.archive-restore-',delete=False) as file:
        pending=Path(file.name)
        try:
            with fetch(name) as response:
                while block:=response.read(1024**2):
                    file.write(block)
                    digest.update(block)
            if file.tell()!=entry['bytes'] or digest.hexdigest()!=entry['sha256']:
                raise ValueError('Restored file failed checksum')
            file.flush()
            os.fsync(file.fileno())
            os.link(pending,output)
            fd=os.open(output.parent,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:
            pending.unlink(missing_ok=True)
    return dict(path=str(output),bytes=entry['bytes'],sha256=entry['sha256'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('key')
    parser.add_argument('member')
    parser.add_argument('output',type=Path)
    parser.add_argument('--config',type=Path,default=Path.home()/'.config/ufo-files/archive-bridge.json')
    args=parser.parse_args()
    print(json.dumps(restore(json.loads(args.config.read_text()),args.key,args.member,args.output)))
