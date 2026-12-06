"""Keep seven restorable daily copies of the field's routing and recovery catalog."""
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import time

from capacity_retention import checked

SLOT_NAMES = [f'day-{n}.tar.gz' for n in range(7)]
REQUIRED = ('capture-storage-pool.json','retention-policy.json')
OPTIONAL = ('station-settings.json','station-runtime/capture/storage-policy.json',
            'uap-lab/live/manual-sessions.json')


def add_data(bundle,name,data):
    item=tarfile.TarInfo(name)
    item.mode=0o600
    item.size=len(data)
    bundle.addfile(item,io.BytesIO(data))


def separate_devices(source,destination):
    return source.stat().st_dev!=destination.stat().st_dev


def snapshot(cfg,last):
    root=Path(cfg['root'])
    volume=Path(cfg['snapshot_volume'])
    if not volume.is_mount() or (volume/'.field-spool-volume').read_text().strip()!=cfg['snapshot_identity']:
        raise OSError('Snapshot destination unavailable')
    folder=volume/'field-station-recovery'
    if folder.is_symlink() or folder.resolve().parent!=volume.resolve():
        raise ValueError('Invalid snapshot directory')
    slot=SLOT_NAMES[datetime.now(timezone.utc).weekday()]
    target=folder/slot
    if target.is_symlink():raise ValueError('Invalid snapshot slot')
    if time.time()-last.get('epoch',0)<6*3600 and last.get('slot')==slot and target.is_file():
        return last
    if not root.is_mount() or (root/'.field-station-volume').read_text().strip()!=cfg['identity']:
        raise OSError('Snapshot source unavailable')
    if not separate_devices(root,volume):
        raise OSError('Snapshots require separate physical storage')
    if shutil.disk_usage(volume).free<2*1024**3:
        raise OSError('Snapshot destination low on space')
    folder.mkdir(mode=0o700,exist_ok=True)
    # Read the routing pair under the same lock as new capture-generation registration.
    with (root/'capture-storage-pool.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        fixed={name:checked(root,name).read_bytes() for name in REQUIRED}
    catalog=[p for pattern in ('retention/receipts/*.json','retention/archive-handoffs/*.json')
             for p in sorted(root.glob(pattern))]
    catalog.extend(root/n for n in OPTIONAL if (root/n).exists())
    hashes={}
    with tempfile.NamedTemporaryFile(dir=folder,prefix='.snapshot-',delete=False) as tmp:
        pending=Path(tmp.name)
        try:
            with tarfile.open(fileobj=tmp,mode='w:gz',compresslevel=1) as bundle:
                for name in [*fixed,*(str(p.relative_to(root)) for p in catalog)]:
                    data=fixed[name] if name in fixed else checked(root,name).read_bytes()
                    json.loads(data)
                    add_data(bundle,name,data)
                    hashes[name]=hashlib.sha256(data).hexdigest()
                add_data(bundle,'checksums.json',json.dumps(hashes,sort_keys=True).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            with tarfile.open(pending,'r|gz') as bundle:
                found={};index_verified=False
                for member in bundle:
                    with bundle.extractfile(member) as stream:
                        data=stream.read()
                    if member.name=='checksums.json':
                        if json.loads(data)!=hashes:raise ValueError('Snapshot index mismatch')
                        index_verified=True
                    else:found[member.name]=hashlib.sha256(data).hexdigest()
                if not index_verified or found!=hashes:raise ValueError('Snapshot checksum mismatch')
            os.replace(pending,target)
            fd=os.open(folder,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:pending.unlink(missing_ok=True)
    return dict(epoch=time.time(),slot=slot,entries=len(hashes),bytes=target.stat().st_size)
