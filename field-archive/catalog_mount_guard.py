"""System mount arbitration. Install as root-owned code; never execute field-account code."""
import argparse
import ctypes
import fcntl
import os
from pathlib import Path
import plistlib
import pwd
import re
import subprocess
import tempfile
import time

SYSTEM=Path('/Library/Application Support/StarPeopleCatalog')
PLIST=Path('/Library/LaunchDaemons/app.starpeople.catalog-primary-mount.plist')
PHYSICAL_NAME='UFO-Field-Primary'
BINDING=SYSTEM/'binding.plist'
MOUNT_METHOD='move-mounted-apfs-by-uuid'
RESERVE_METHOD='reserve-path-on-primary-loss'
MARKER='.starpeople-catalog-reservation'


def reserve_path(identity):
    return Path('/Volumes') / ('StarPeople-Catalog-Reserve-' + identity)


def reserved(path, identity):
    try:
        marker = path / MARKER
        return (not path.is_symlink() and not path.is_mount() and path.is_dir()
                and path.parent.stat().st_uid == 0 and path.stat().st_mode & 0o222 == 0
                and marker.is_file() and not marker.is_symlink() and marker.stat().st_uid == 0
                and marker.stat().st_mode & 0o222 == 0
                and marker.read_text() == identity and set(path.iterdir()) == {marker})
    except OSError:
        return False


def prepare_reservation(identity, owner):
    path = reserve_path(identity)
    if reserved(path, identity):
        if path.stat().st_uid not in (0, owner):
            raise OSError('Unexpected reservation owner')
        os.chown(path, owner, -1, follow_symlinks=False)
        return
    if os.path.lexists(path):
        raise OSError('Unexpected object at reservation staging path')
    tmp = Path(tempfile.mkdtemp(prefix='.starpeople-reserve-', dir=path.parent))
    try:
        store(tmp / MARKER, identity.encode(), 0o444)
        tmp.chmod(0o555)
        os.chown(tmp, owner, -1, follow_symlinks=False)
        publish_reservation(tmp, path, identity)
    finally:
        if tmp.exists():
            tmp.chmod(0o700)
            (tmp / MARKER).unlink(missing_ok=True)
            tmp.rmdir()


def publish_reservation(source, root, identity):
    if not reserved(source, identity):
        raise OSError('Verified reservation directory unavailable')
    libc = ctypes.CDLL(None,use_errno=True)
    if libc.renamex_np(os.fsencode(source), os.fsencode(root), 0x04 | 0x10):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    if not reserved(root, identity):
        raise OSError('Could not confirm permanent reservation')


def reserve_after_loss(identity, root, state):
    if not (state/'reserve-request').is_file() or not any((state/n).is_file() for n in ('promoting','promoted')):
        return
    if reserved(root, identity) or root.is_mount() or root.is_symlink():
        return
    result = call('/usr/sbin/diskutil','apfs','list','-plist')
    if result.returncode:
        raise OSError('Cannot verify physical inventory')
    ids = [v.get('APFSVolumeUUID') for c in plistlib.loads(result.stdout)['Containers'] for v in c['Volumes']]
    if not ids or None in ids or identity in ids:
        return
    if os.path.lexists(root):
        if not root.is_dir() or root.stat().st_uid != 0 or any(root.iterdir()):
            raise OSError('Existing service directory cannot be reserved safely')
        root.rmdir()
    publish_reservation(reserve_path(identity), root, identity)


def call(*args):
    return subprocess.run(list(args),capture_output=True,timeout=30)


def volume(value):
    result=call('/usr/sbin/diskutil','info','-plist',str(value))
    return plistlib.loads(result.stdout) if result.returncode==0 else {}


def store(path,data,mode):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            os.fchmod(f.fileno(),mode);f.write(data);f.flush();os.fsync(f.fileno());tmp.replace(path)
        finally:tmp.unlink(missing_ok=True)


def move_mount(source, root, identity):
    """Move the live mount point without unloading an encrypted volume's key."""
    source = Path(source)
    if source == root or source.parent != root.parent:
        raise OSError('Expected two mount paths in the same directory')
    before = volume(identity)
    device = before.get('DeviceIdentifier')
    if (not device or before.get('VolumeUUID') != identity
            or before.get('MountPoint') != str(source) or before.get('Locked') is True):
        raise OSError('Physical mount identity changed')
    if os.path.lexists(root):
        # A mount or an occupied path is never replaced. A remnant of an
        # earlier root-supervised mount may be an empty, root-owned directory.
        if root.is_mount() or root.is_symlink() or root.lstat().st_uid != 0:
            raise OSError('Canonical path occupied')
        root.rmdir()
    libc = ctypes.CDLL(None, use_errno=True)
    # Darwin RENAME_EXCL | RENAME_NOFOLLOW_ANY. Both paths are absolute.
    if libc.renamex_np(os.fsencode(source), os.fsencode(root), 0x04 | 0x10):
        error = ctypes.get_errno()
        raise OSError(error, 'Unable to move mounted volume in place: ' + os.strerror(error))
    after = volume(identity)
    if (after.get('DeviceIdentifier') != device or after.get('VolumeUUID') != identity
            or after.get('MountPoint') != str(root)
            or after.get('Locked') is True):
        raise OSError('Could not verify moved mount point')


def tick(identity,root,state):
    with (SYSTEM/'mount.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if plistlib.loads(BINDING.read_bytes()).get('mount_method') == RESERVE_METHOD:
            observed = SYSTEM/'primary-observed.plist'
            if not observed.exists() and not any((state/name).exists() for name in ('promoting','promoted','maintenance')):
                info = volume(identity)
                if info.get('VolumeUUID') == identity and info.get('MountPoint') == str(root):
                    owner = pwd.getpwnam(state.parts[2]).pw_uid
                    prepare_reservation(identity, owner)
                    store(observed, plistlib.dumps(dict(uuid=identity,primary=str(root),device=info['DeviceIdentifier'],
                                                        method=RESERVE_METHOD,epoch=time.time())), 0o644)
            reserve_after_loss(identity, root, state)
            return
        if any((state/name).exists() for name in ('promoted','promoting','maintenance')):return
        observed = SYSTEM/'primary-observed.plist'
        if root.is_mount() and observed.exists():return
        info=volume(identity)
        if info.get('VolumeUUID')!=identity:return
        location=info.get('MountPoint')
        if location == str(root) and info.get('DeviceIdentifier') and info.get('Locked') is not True:
            if not observed.exists():
                receipt = dict(uuid=identity, primary=str(root), device=info['DeviceIdentifier'], epoch=time.time())
                store(observed, plistlib.dumps(receipt), 0o644)
            return
        if root.is_mount():return
        if location:
            if info.get('VolumeName')!=PHYSICAL_NAME or location!=str(Path('/Volumes')/PHYSICAL_NAME):return
            move_mount(Path(location),root,identity)
            return
        if info.get('Locked') is True:return
        if root.is_symlink() or (root.exists() and any(root.iterdir())):return
        # Only create the fixed, empty canonical directory for the verified UUID.
        root.mkdir(exist_ok=True,mode=0o755)
        result=call('/usr/sbin/diskutil','mount','-mountPoint',str(root),identity)
        if result.returncode:raise OSError('Verified primary could not be mounted')


def install(identity,root,state,source=None,reserve=False):
    if os.geteuid()!=0:raise PermissionError('macOS administrator approval required')
    if not re.fullmatch(r'[0-9A-Fa-f-]{36}',identity) or not re.fullmatch(r'/Volumes/[A-Za-z0-9_-]+',str(root)):
        raise ValueError('Invalid volume parameters')
    if not re.fullmatch(r'/Users/[A-Za-z0-9_-]+/ufo-field/storage-recovery/live-catalog',str(state)):
        raise ValueError('Invalid arbitration state path')
    if not root.is_mount() or volume(root).get('VolumeUUID')!=identity:raise ValueError('Primary identity changed')
    SYSTEM.mkdir(mode=0o755,parents=True,exist_ok=True)
    if SYSTEM.is_symlink() or SYSTEM.stat().st_uid!=0:raise ValueError('Untrusted system install directory')
    script=SYSTEM/'mount_guard.py'
    (SYSTEM/'primary-observed.plist').unlink(missing_ok=True)
    store(script,source if source is not None else Path(__file__).read_bytes(),0o755)
    if not (SYSTEM/'mount.lock').exists():store(SYSTEM/'mount.lock',b'',0o444)
    job=dict(Label='app.starpeople.catalog-primary-mount',RunAtLoad=True,StartInterval=15,
             ProgramArguments=['/usr/bin/python3','-I',str(script),'tick',identity,str(root),str(state)])
    store(PLIST,plistlib.dumps(job),0o644)
    domain='system/'+job['Label']
    if call('/bin/launchctl','print',domain).returncode:
        result=call('/bin/launchctl','bootstrap','system',str(PLIST))
        if result.returncode:raise OSError('System mount supervisor failed to load')
    store(BINDING,plistlib.dumps(dict(primary_uuid=identity,primary=str(root),physical_name=PHYSICAL_NAME,state_dir=str(state),mount_method=RESERVE_METHOD if reserve else MOUNT_METHOD)),0o644)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['install','tick'])
    p.add_argument('identity');p.add_argument('root',type=Path);p.add_argument('state',type=Path)
    p.add_argument('--reserve-on-loss',action='store_true')
    a=p.parse_args()
    if a.action == 'install':
        install(a.identity,a.root,a.state,reserve=a.reserve_on_loss)
    else:
        try:
            tick(a.identity,a.root,a.state)
        except Exception as exc:
            failure = dict(uuid=a.identity, epoch=time.time(), error=str(exc), code=getattr(exc,'errno',None) or 0)
            store(SYSTEM/'mount-error.plist', plistlib.dumps(failure), 0o644)
            raise
