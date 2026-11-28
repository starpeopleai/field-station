"""Read-only local spectrum data for the browser overlay; never opens a receiver."""
import json,os,time
from pathlib import Path

def snapshot(path=None):
    path=Path(path or os.environ.get('RF_LIVE_PATH','/Volumes/UFO-Field/signal-spool/live.json'))
    try:data=json.loads(path.read_text())
    except (OSError,ValueError):return dict(receivers={},available=False,local_hour=time.localtime().tm_hour)
    receivers={}
    for role in ('narrow','wide'):
        row=data.get('receivers',{}).get(role)
        if not isinstance(row,dict):continue
        receivers[role]={key:row.get(key) for key in ('timestamp','range_hz','average_db','average_power_db','maximum_db')}
    if 'narrow' in receivers:
        try:
            sweeps=json.loads((path.parent/'narrow'/'waterfall.json').read_text())
            if 0 <= time.time()-sweeps['timestamp'] < 5 and sweeps['low_hz']==receivers['narrow']['range_hz'][0]:
                receivers['narrow']['sweeps']=sweeps
        except (OSError,ValueError,KeyError,TypeError):pass
    return dict(receivers=receivers,available=bool(receivers),server_epoch=time.time(),local_hour=time.localtime().tm_hour)
