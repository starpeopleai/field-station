"""Keep the newest anomalous detections ready for their first reviewer."""
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path

from review_playback import event_lease, media_dir, pin_segment

LIMIT = 8
WINDOW = 180
MARKERS = ('local-media-retired.json', 'label-queue-dismissed.json', 'review-completion.json')

def eligible(folder):
    return not folder.is_symlink() and (folder/'event.json').is_file() and not any((folder/name).exists() for name in MARKERS)

def cache_dir(data):
    return Path(data).parent/'review-prewarm'

def activate(data, key, folder):
    cache = cache_dir(data)/key
    target = folder/'review-clip.json'
    if target.exists() or not cache.is_dir():
        return
    with event_lease(folder) as acquired:
        if not acquired or target.exists() or not eligible(folder) or not cache.is_dir():
            return
        output = media_dir(data, key)
        if output.is_symlink():
            raise ValueError('Unsafe review directory')
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            for name in ('review.mp4','playback.mp4'):
                staged = Path(tmp)/name
                pin_segment(cache/name, staged)
                staged.replace(output/name)
        (cache/'review-clip.json').replace(target)
        shutil.rmtree(cache)

def warm(data, key):
    from email_review import _prepare
    if not re.fullmatch('[a-f0-9]{32}',key):
        return
    root = cache_dir(data)
    folder = Path(data).parent/'notifications/outbox'/key
    if (root/key).exists() or (folder/'review-clip.json').exists() or not eligible(folder):
        return
    root.mkdir(exist_ok=True)
    if shutil.disk_usage(root).free < 2*1024**3:
        return
    with event_lease(folder) as acquired:
        if not acquired or (folder/'review-clip.json').exists() or (root/key).exists() or not eligible(folder):
            return
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp)/'media'
            result = _prepare(data,key,stage)
            if result.get('state') != 'ready':
                return False
            stage.rename(root/key)
    entries = sorted((p for p in root.iterdir() if re.fullmatch('[a-f0-9]{32}',p.name)),key=lambda p:p.name)
    def modified(p):
        try:return p.stat().st_mtime
        except FileNotFoundError:return 0
    for entry in sorted(entries,key=modified,reverse=True)[LIMIT:]:
        event = folder.parent/entry.name
        with event_lease(event) as acquired:
            if acquired and entry.exists():
                shutil.rmtree(entry)
    return True

def watch(data):
    from recognition.recognition_alerts import recent_detections
    seen = {}
    while True:
        try:
            now = time.time()
            seen = {k:v for k,v in seen.items() if v>now-WINDOW}
            rows,_ = recent_detections(Path(data).parent,now-WINDOW)
            for row in rows:
                key = row['id']
                if row['label']=='anomalous' and key not in seen and now-row['created']>=5:
                    try:
                        finished = warm(data,key)
                    except Exception:
                        logging.exception('Could not prepare review clip %s',key)
                        finished = True
                    if finished is not False:
                        seen[key] = row['created']
                    break
        except Exception:
            logging.exception('Could not prepare incoming review clip')
        time.sleep(2)
