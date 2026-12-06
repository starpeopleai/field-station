"""Local, pressure-triggered reclamation of reproducible review files."""
import argparse
from contextlib import nullcontext
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from capacity_retention import checked, save

GIB = 1024**3


def candidates(root):
    for directory, pattern in [('station-runtime/review-cache', r'[0-9a-f]{64}\.[0-9a-f]{32}\.tmp'),
                               ('uap-lab', r'review-leases\.[0-9a-f]{32}\.tmp')]:
        for p in (root/directory).glob('*.tmp'):
            if re.fullmatch(pattern, p.name):
                yield p, None
    for directory in ('review-playback', 'station-runtime/review-videos'):
        for p in (root/directory).glob('*/*/playback.mp4'):
            if re.fullmatch('[0-9a-f]{32}', p.parent.name):
                yield p, p.with_name('review.mp4')


def open_paths():
    result = subprocess.run(['/usr/sbin/lsof','-nP','-Fn','-u',str(os.getuid())],
                            capture_output=True, timeout=45)
    if result.returncode != 0:
        raise OSError('Cannot verify open files')
    return {os.path.realpath(os.fsdecode(line[1:])) for line in result.stdout.splitlines()
            if line.startswith(b'n/')}


def playable(path, ffprobe):
    result=subprocess.run([ffprobe,'-v','error','-select_streams','v:0',
                           '-show_entries','stream=width,height:format=duration','-of','json',str(path)],
                          capture_output=True,timeout=15)
    if result.returncode:
        return False
    data=json.loads(result.stdout)
    return (any(v.get('width',0)>0 and v.get('height',0)>0 for v in data.get('streams',[]))
            and float(data['format'].get('duration',0))>0)


def clean(cfg, previous):
    from review_playback import event_lease
    root = Path(cfg['root'])
    if not root.is_mount() or (root/'.field-station-volume').read_text().strip() != cfg['identity']:
        raise OSError('Field SSD unavailable')
    volumes = [root]
    for spec in json.loads((root/'capture-storage-pool.json').read_text())['volumes']:
        v = Path(spec['volume'])
        if v.is_mount() and (v/'.field-spool-volume').read_text().strip() == spec['identity']:
            volumes.append(v)
    rows = {}
    pressure = {}
    for volume in volumes:
        free = shutil.disk_usage(volume).free
        limit = cfg['target_gib'] if previous.get(str(volume),{}).get('pressure') else cfg['start_gib']
        rows[str(volume)] = dict(free_bytes=free, pressure=free < limit*GIB, removed_bytes=0, removed_files=0)
        if rows[str(volume)]['pressure']:
            pressure[volume.stat().st_dev] = volume
    if not pressure:
        return rows
    now = time.time()
    opened = None
    removed = 0
    for path, native in candidates(root):
        if not pressure or removed >= cfg['batch_gib']*GIB:
            break
        try:
            st = path.stat()
            volume = pressure.get(st.st_dev)
            if not volume or now-st.st_mtime < cfg['minimum_age_hours']*3600 or path.is_symlink():
                continue
            if native and (native.is_symlink() or not native.is_file() or not native.stat().st_size):
                continue
            checked(root, path.relative_to(root))
            if native:
                checked(root,native.relative_to(root))
            if opened is None:
                opened = open_paths()
            if str(path.resolve()) in opened:
                continue
            event = root/'notifications/outbox'/path.parent.name
            with (event_lease(event) if native else nullcontext(True)) as acquired:
                if not acquired or not os.path.samestat(path.stat(),st):
                    continue
                if native and (not native.is_file() or not native.stat().st_size or native.is_symlink()):
                    continue
                if native and not playable(native,cfg['ffprobe']):
                    continue
                if path.stat().st_mtime_ns != st.st_mtime_ns:
                    continue
                path.unlink()
                row = rows[str(volume)]
                row['removed_bytes'] += st.st_size
                row['removed_files'] += 1
                removed += st.st_size
                row['free_bytes'] = shutil.disk_usage(volume).free
                if row['free_bytes'] >= cfg['target_gib']*GIB:
                    row['pressure'] = False
                    del pressure[st.st_dev]
        except FileNotFoundError:
            continue
    return rows


def run(cfg):
    state = Path(cfg['state_dir'])
    state.mkdir(parents=True,exist_ok=True)
    with (state/'cleanup.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        status = state/'cleanup.json'
        old = json.loads(status.read_text()) if status.exists() else {}
        backup=old.get('snapshot',{})
        backup_error=None
        if cfg.get('snapshot_volume'):
            from recovery_snapshot import snapshot
            try:
                backup=snapshot(cfg,backup)
            except Exception as exc:
                backup_error=str(exc)
        try:
            rows = clean(cfg,old.get('volumes',{}))
        except Exception as exc:
            save(status,dict(old,phase='retry_pending',epoch=time.time(),error=str(exc),snapshot=backup,snapshot_error=backup_error))
            raise
        save(status,dict(phase='retry_pending' if backup_error else 'complete',epoch=time.time(),volumes=rows,snapshot=backup,snapshot_error=backup_error,
                         total_removed_bytes=old.get('total_removed_bytes',0)+sum(r['removed_bytes'] for r in rows.values())))


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--config',required=True,type=Path)
    cfg = json.loads(p.parse_args().config.read_text())
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'uap-lab'))
    run(cfg)
