"""Resolve capture times independently of review and queue insertion times."""
import math
import random
import sqlite3
from contextlib import closing
from itertools import batched
from pathlib import Path

def bounds(start,end):
    def parse(value):
        if value in (None,''):
            return None
        stamp=float(value)
        if not math.isfinite(stamp):
            raise ValueError('Invalid capture time')
        return stamp
    start,end=parse(start),parse(end)
    if start is not None and end is not None and end<start:
        raise ValueError('End must follow start')
    return start,end

def includes(stamp,start,end):
    return isinstance(stamp,(int,float)) and (start is None or stamp>=start) and (end is None or stamp<end+1)

def _scan_threshold(db):
    # Sample up to 16 windows across the history since missing times can cluster.
    # COUNT(captured) over the entire table would itself require a full scan.
    last=db.execute('SELECT max(rowid) FROM events').fetchone()[0] or 0
    width=32
    stride=max(width,math.ceil(last/16))
    # Vary the offset within each stride so periodic gaps don't line up with
    # every probe. A local seed keeps the plan stable across repeated polls.
    rng=random.Random(0)
    timed=0
    for first in range(1,last+1,stride):
        size=min(stride,last-first+1)
        start=first+rng.randint(0,max(0,size-width))
        timed+=db.execute('SELECT count(captured) FROM events WHERE rowid BETWEEN ? AND ?',
                          (start,start+width-1)).fetchone()[0]
    # Scan at 1/8 of estimated timed rows. Even a NULL-only scan has a cost,
    # so keep indexed lookups for very small requests.
    return max(last/64,timed*stride/width/8)

def _capture_times(path,rows,reviews):
    query='SELECT id,captured,pts FROM events WHERE captured IS NOT NULL'
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('BEGIN')  # Keep a single read snapshot across sampling and lookup batches.
        needed=set()
        threshold=None
        for row in rows:
            event=row.get('video_id') or row['id']
            # Reviewed frames may need a PTS offset even with a detection time.
            if row.get('detected_epoch') and (event,row.get('sample_id') or event) not in reviews:
                continue
            if threshold is None:
                threshold=_scan_threshold(db)
            needed.add(event)
            if len(needed) >= threshold:
                needed.clear()
                return {key:(epoch,pts) for key,epoch,pts in db.execute(query)}

        times={}
        for batch in batched(needed,500):
            placeholders=','.join('?'*len(batch))
            for key,epoch,pts in db.execute(f'{query} AND id IN ({placeholders})',batch):
                times[key]=(epoch,pts)
        return times

def filter_objects(data,rows,records,start,end):
    reviews={(r.get('event_id'),r.get('sample_id') or r.get('event_id')):r for r in records}
    times={}
    path=Path(data)/'observation-metrics/capture-times-v3.sqlite3'
    if path.is_file():
        if iter(rows) is rows:
            rows=list(rows)
        times=_capture_times(path,rows,reviews)
    result=[]
    for row in rows:
        event=row.get('video_id') or row['id']
        epoch,pts=times.get(event,(None,None))
        sample=row.get('sample_id') or event
        r=reviews.get((event,sample))
        stamp=row.get('detected_epoch') or epoch
        if stamp is None:
            if r is not None:
                stamp=r.get('captured_epoch') or (r.get('pre_review_models') or {}).get('captured_epoch')
            stamp=stamp or row.get('captured_epoch')
        elif r is not None and pts is not None and isinstance(r.get('pts_seconds'),(int,float)):
            stamp+=r['pts_seconds']-pts
        if includes(stamp,start,end):
            result.append(dict(row,captured_epoch=stamp))
    return result

def matching_clips(data,start,end):
    """Return recorded excerpts with a documented capture interval."""
    import json
    from urllib.parse import quote
    clips=[]
    for index in (Path(data)/'runs').glob('recording-*/capture-clips.json'):
        try:
            records=json.loads(index.read_text())
        except (OSError,ValueError):
            continue
        for clip in records:
            name=clip['file']
            if Path(name).name!=name or not name.endswith('.mp4') or not (index.parent/name).is_file():
                continue
            if (start is None or clip['end']>start) and (end is None or clip['start']<end+1):
                clips.append(dict(title=clip['title'],url='/results/'+quote(index.parent.name)+'/'+quote(name)))
    return clips
