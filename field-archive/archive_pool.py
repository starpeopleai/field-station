"""Choose only mounted, identity-checked archive stores with space for a whole package."""
from contextlib import contextmanager
import fcntl
import plistlib
import shutil
import subprocess
from pathlib import Path


def available(store):
    volume = Path(store['volume'])
    if not volume.is_mount():
        return False
    try:
        info = plistlib.loads(subprocess.check_output(
            ['/usr/sbin/diskutil', 'info', '-plist', str(volume)], timeout=10))
        root = Path(store['root'])
        return (info.get('VolumeUUID') == store['uuid'] and root.is_relative_to(volume)
                and root.resolve() == volume.resolve()/root.relative_to(volume))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def destinations(cfg):
    volume = Path(cfg['archive_volume'])
    primary = dict(volume=str(volume), uuid=cfg['archive_uuid'], root=str(volume / 'field-archive'))
    return [primary, *cfg.get('additional_stores', [])]


def choose_store(stores, key, size, reserve):
    mounted = [s for s in stores if available(s)]
    for store in mounted:
        folder = Path(store['root']) / key
        if not folder.is_symlink() and (folder / 'recording.tar').is_file():
            return store
    for store in mounted:
        if shutil.disk_usage(store['volume']).free >= size + reserve:
            return store
    raise OSError('No mounted archive destination has room above its reserve')


def signature(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]

@contextmanager
def writer_slot(directory, volume):
    """Serialize admission and transfers to the same physical disk across workers."""
    if not directory:
        yield
        return
    path = Path(directory)
    path.mkdir(parents=True,exist_ok=True)
    with (path/f'{Path(volume).stat().st_dev}.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
