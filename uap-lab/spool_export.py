"""Reconstruct provisional sessions from durable video and RF, including delayed analysis."""
import json,os,shutil,threading,time,math
from pathlib import Path
from datetime import datetime,timezone
import lab
from spool_events import atomic

def export_event(root,path):
    event=json.loads(path.read_text())
    if event.get('kind')=='sustained_motion' and event.get('state')!='exported':
        from spool_session_storage import active_export
        with active_export(path) as acquired:
            if acquired:return _export_event(root,path,event)
        return
    return _export_event(root,path,event)

def _export_event(root,path,event):
    if event.get('state')=='exported':return
    sustained=event.get('kind')=='sustained_motion'
    if sustained:
        from sustained_motion import index_session
        index_session(lab.DATA,event)
    folder=lab.STATION/'sessions'/event['session_id']
    if (folder/'manifest.json').exists():
        event.update(state='exported',exported_epoch=time.time());atomic(path,event);return
    generation=root/event['generation']
    # Validate the entire index before exporting, but retain only the event window.
    relevant=[]
    with (generation/'segments-index.jsonl').open() as index:
        for line in index:
            segment=json.loads(line)
            if segment['end']>event['start_pts'] and segment['start']<event['end_pts']:
                relevant.append(segment)
    if not relevant:return
    if sustained and (relevant[0]['start']>event['start_pts']+.05 or any(b['start']-a['end']>.05 for a,b in zip(relevant,relevant[1:]))):
        raise ValueError('Sustained event source has a gap; keeping the original segments for recovery')
    closed=(generation/'closed.json').exists()
    if relevant[-1]['end']<event['end_pts'] and not closed:return
    from spool_session_storage import prepare,retain_segment
    prepare(lab.STATION,generation,folder)
    folder.mkdir(exist_ok=True);segments_dir=folder/'buffer-segments';segments_dir.mkdir(exist_ok=True)
    if generation.stat().st_dev != segments_dir.stat().st_dev:
        config=lab.STATION/'capture-storage-pool.json'
        policy=json.loads(config.read_text()) if config.exists() else {}
        reserve=max(policy.get('minimum_free_bytes',0),policy.get('rotation_free_bytes',2*1024**3))
        missing=sum((generation/s['file']).stat().st_size for s in relevant if not (segments_dir/s['file']).exists())
        if shutil.disk_usage(segments_dir).free-missing<reserve:
            return  # Keep the event and its source-generation pin pending.
    start=max(event['start_pts'],relevant[0]['start']);end=min(event['end_pts'],relevant[-1]['end'])
    anchor=event['frame_epoch']-event['onset_pts'];segments=[]
    for original in relevant:
        segment=dict(original,start_epoch=anchor+original['start'],end_epoch=anchor+original['end']);source=generation/segment['file'];dest=segments_dir/segment['file']
        retain_segment(source,dest)
        segments.append(segment)
        for bucket in range(max(0,math.floor(segment['start'])-1),math.ceil(segment['end'])+1):
            source=generation/f'frame-times-{bucket:09d}.jsonl'
            if source.exists():shutil.copy2(source,segments_dir/source.name)
    native_journal=generation/'candidates'/(event['session_id']+'.jsonl')
    if native_journal.exists():shutil.copy2(native_journal,folder/'provisional-candidates.jsonl')
    rf=[]
    rf_sources=[generation/'rf.jsonl',*[generation/f'rf-{bucket:012d}.jsonl' for bucket in range(int((anchor+start)//60),int((anchor+end)//60)+1)]]
    for rf_source in rf_sources:
        if not rf_source.exists():continue
        for line in rf_source.read_text().splitlines():
            try:row=json.loads(line)
            except ValueError:continue
            epoch=row.get('captured_epoch',0)
            if anchor+start<=epoch<=anchor+end:rf.append(dict(captured_at=datetime.fromtimestamp(epoch,timezone.utc).isoformat(),elapsed_seconds=epoch-anchor-start,spectrum=row['spectrum']))
    rfpath=folder/'rf.jsonl';tmp=rfpath.with_suffix('.tmp');tmp.write_text(''.join(json.dumps(r)+'\n' for r in rf));tmp.replace(rfpath)
    atomic(folder/'buffer-state.json',dict(state='queued',folder=str(folder),requested_start_epoch=anchor+start,requested_end_epoch=anchor+end,requested_prebuffer_start_epoch=anchor+event['start_pts'],segments=segments,tail_complete=end>=event['end_pts']))
    manifest=dict(id=event['session_id'],title='Provisional motion',state='completed',created=event['created'],started_epoch=anchor+start,started_at=datetime.fromtimestamp(anchor+start,timezone.utc).isoformat(),stopped_epoch=anchor+end,elapsed_seconds=end-start,buffered_capture=True,provisional=True,capture_origin='provisional_motion',classification_state='pending',video_archive='video.mkv',video_playback=dict(state='queued',file='video.mp4'),frame_export_mode='selected',frame_fps=60,video_fps=60,frames=dict(state='queued',mode='selected',fps=60,count=0),pre_roll_seconds=10,pre_roll_actual_seconds=event['onset_pts']-start,pre_roll_complete=event['onset_pts']-start>=9.99,post_roll_seconds=10,post_roll_actual_seconds=max(0,end-event.get('last_seen_pts',event['onset_pts'])),post_roll_complete=end-event.get('last_seen_pts',event['onset_pts'])>=9.99,capture_interrupted=event.get('interrupted',False),window_limited=event.get('finish_reason')=='window_limit' or event['end_pts']-event['start_pts']>=59.99,buffer_tail_complete=end>=event['end_pts'],rf_records=len(rf),spool_generation=event['generation'],timing='Original capture PTS retained; UTC is host receipt time, not calibrated exposure time.',files={})
    if sustained:manifest.update(title='Sustained motion',capture_origin='sustained_motion',window_limited=False)
    from station_location import location_at
    manifest['observation_location']=location_at(lab.STATION,manifest['started_epoch'])
    manifest['location_scope']='session_start'
    atomic(folder/'provisional.json',dict(schema_version=2,session_id=event['session_id'],created=event['created'],state='captured',classification='unclassified',model_id=event.get('model_id'),automatic_deletion=False))
    # Publish completion last so other workers never observe a half-copied session.
    if not (folder/'manifest.json').exists():atomic(folder/'manifest.json',manifest)
    event.update(state='exported',exported_epoch=time.time());atomic(path,event)

def watch(root):
    root=Path(root)
    while True:
        try:
            for path in root.glob('run-*/events/*.json'):export_event(root,path)
        except Exception as exc:print('Spool event export:',str(exc),flush=True)
        time.sleep(2)
