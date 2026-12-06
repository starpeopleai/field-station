"""System mount arbitration. Install as root-owned code; never execute field-account code."""
import argparse
import ctypes
import fcntl
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile

SYSTEM=Path('/Library/Application Support/StarPeopleCatalog')
PLIST=Path('/Library/LaunchDaemons/app.starpeople.catalog-primary-mount.plist')
PHYSICAL_NAME='UFO-Field-Primary'
BINDING=SYSTEM/'binding.plist'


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
    if not source.is_mount() or source.is_symlink() or source.parent != root.parent:
        raise OSError('Expected two mount paths in the same directory')
    before = volume(source)
    if before.get('VolumeUUID') != identity or before.get('MountPoint') != str(source):
        raise OSError('Physical mount identity changed')
    if os.path.lexists(root):
        # A mount or an occupied path is never replaced. A remnant of an
        # earlier root-supervised mount may be an empty, root-owned directory.
        if root.is_mount() or root.is_symlink() or root.lstat().st_uid != 0:
            raise OSError('Canonical path occupied')
        root.rmdir()
    original_device = source.stat().st_dev
    libc = ctypes.CDLL(None, use_errno=True)
    # Darwin RENAME_EXCL | RENAME_NOFOLLOW_ANY. Both paths are absolute.
    if libc.renamex_np(os.fsencode(source), os.fsencode(root), 0x04 | 0x10):
        raise OSError(ctypes.get_errno(), 'Unable to move mounted volume in place')
    after = volume(root)
    if (not root.is_mount() or root.stat().st_dev != original_device
            or after.get('VolumeUUID') != identity or after.get('MountPoint') != str(root)
            or after.get('Locked') is True):
        raise OSError('Could not verify moved mount point')


def tick(identity,root,state):
    with (SYSTEM/'mount.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if any((state/name).exists() for name in ('promoted','promoting','maintenance')) or root.is_mount():return
        info=volume(identity)
        if info.get('VolumeUUID')!=identity:return
        location=info.get('MountPoint')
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


def install(identity,root,state,source=None):
    if os.geteuid()!=0:raise PermissionError('macOS administrator approval required')
    if not re.fullmatch(r'[0-9A-Fa-f-]{36}',identity) or not re.fullmatch(r'/Volumes/[A-Za-z0-9_-]+',str(root)):
        raise ValueError('Invalid volume parameters')
    if not re.fullmatch(r'/Users/[A-Za-z0-9_-]+/ufo-field/storage-recovery/live-catalog',str(state)):
        raise ValueError('Invalid arbitration state path')
    if not root.is_mount() or volume(root).get('VolumeUUID')!=identity:raise ValueError('Primary identity changed')
    SYSTEM.mkdir(mode=0o755,parents=True,exist_ok=True)
    if SYSTEM.is_symlink() or SYSTEM.stat().st_uid!=0:raise ValueError('Untrusted system install directory')
    script=SYSTEM/'mount_guard.py'
    store(script,source if source is not None else Path(__file__).read_bytes(),0o755)
    if not (SYSTEM/'mount.lock').exists():store(SYSTEM/'mount.lock',b'',0o444)
    job=dict(Label='app.starpeople.catalog-primary-mount',RunAtLoad=True,StartInterval=15,
             ProgramArguments=['/usr/bin/python3','-I',str(script),'tick',identity,str(root),str(state)])
    store(PLIST,plistlib.dumps(job),0o644)
    domain='system/'+job['Label']
    if call('/bin/launchctl','print',domain).returncode:
        result=call('/bin/launchctl','bootstrap','system',str(PLIST))
        if result.returncode:raise OSError('System mount supervisor failed to load')
    store(BINDING,plistlib.dumps(dict(primary_uuid=identity,primary=str(root),physical_name=PHYSICAL_NAME,state_dir=str(state),mount_method='move-mounted-apfs')),0o644)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['install','tick'])
    p.add_argument('identity');p.add_argument('root',type=Path);p.add_argument('state',type=Path)
    a=p.parse_args();(install if a.action=='install' else tick)(a.identity,a.root,a.state)
