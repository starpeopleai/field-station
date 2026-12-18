"""Fast human labeling of saved detection crops; never auto-completes a session."""
import hashlib,json,re,time,os
from functools import lru_cache
from pathlib import Path
from email_training import LABELS,store_review,canonical_label

def read(path,default=None):
 try:return json.loads(path.read_text())
 except (OSError,ValueError):return default

def folder(data,key):
 if not re.fullmatch('[a-f0-9]{32}',str(key)):raise ValueError('Invalid detection')
 root=Path(data).parent/'notifications/outbox';target=root/key
 if target.is_symlink() or not (target/'event.json').is_file():raise ValueError('Detection is no longer available')
 return target

def image_path(data,key,full=False):
 target=folder(data,key);event=read(target/'event.json',{})
 from review_color import request
 request(target)
 color=target/('color-object.jpg' if full else 'color-detail.jpg')
 if color.is_file() and not color.is_symlink():return color
 names=['object.png','source-frame.png'] if full else ['object-detail.png',event.get('native_crop','native-object.png')]
 for name in names:
  path=target/name
  if path.is_file() and not path.is_symlink() and path.resolve().parent==target.resolve():return path
 if not full:
  recovered=target/'color-native-object.png'
  if not recovered.is_symlink() and recovered.is_file() and hashlib.sha256(recovered.read_bytes()).hexdigest()==event.get('native_crop_sha256'):
   return recovered
 raise ValueError('Detection image unavailable')

def _detection_row(root,key,release,include_obsolete,cleared_before):
 """Use the same event for the suppression check and the displayed row."""
 target=root/key
 if read(target/'label-queue-dismissed.json',{}).get('dismissed'):return None
 state=read(target/'delivery.json',{}).get('state')
 if state in ('cancelled','expired'):return None
 e=read(target/'event.json',{})
 if state=='suppressed' and not e.get('review_only'):return None
 obsolete=(release.get('state')=='deployed' and release.get('health_verified')
           and e.get('model')!=release.get('version') and e.get('created_epoch',float('inf'))<=release['deployed_epoch']
           and (release.get('clear_candidate_backlog') or time.time()-e.get('created_epoch',time.time())>=48*3600))
 name=e.get('native_crop','native-object.png')
 if (include_obsolete or not obsolete) and e.get('created_epoch',0)>cleared_before and name in ('native-object.png','object.png') and (target/name).is_file():
  return dict(kind='detection',id=key,created=float(e.get('created_epoch',0)),suggested_label=e.get('classification','unknown'),
              image_url='/api/label-queue/image?id='+key,frame_url='/api/label-queue/image?full=1&id='+key,review_url='/email-review?id='+key)
 return None

def _reviewed_ids(records):
 return frozenset(r.get('event_id') for r in records if r.get('human_confirmed') and not r.get('deleted'))

def _manifest_identity(stat):
 return (stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)

def _manifest_rows(manifest):
 value=read(manifest,{})
 rows=value.get('examples') if isinstance(value,dict) else None
 if not isinstance(rows,list) or any(not isinstance(r,dict) or not isinstance(r.get('event_id'),str) for r in rows):
  raise ValueError('Invalid review index')
 return rows

def _check_listing_fresh(root,mtime_ns):
 # Replacing an existing review leaves the examples directory unchanged.
 # Pending markers precede the save and history receipts precede publication.
 _check_manifest_fresh(root/'examples',mtime_ns)
 try:
  if (root/'history').stat().st_mtime_ns>mtime_ns:raise ValueError('Unpublished receipt')
 except FileNotFoundError:pass
 try:
  with os.scandir(root/'pending-index') as entries:
   if any(e.name.endswith('.json') for e in entries):raise ValueError('Pending review')
 except FileNotFoundError:pass

@lru_cache(maxsize=1)
def _manifest_reviewed_ids(manifest,identity):
 # Keep only event IDs for one manifest version. Failed reads must retry.
 return _reviewed_ids(_manifest_rows(manifest))

def _listing_reviewed_ids(data):
 import fcntl
 from email_training import current_review_index
 root=data/'email-reviews';manifest=root/'training-manifest.json';examples=root/'examples'
 def snapshot():
  stat=manifest.stat()
  _check_listing_fresh(root,stat.st_mtime_ns)
  return stat,_manifest_reviewed_ids(manifest,_manifest_identity(stat))

 # Retry a completed publication. An interrupted one can leave the same
 # manifest in place, so check for outstanding writes even on a cache hit.
 try:
  for _ in range(2):
   stat,reviewed=snapshot()
   if _manifest_identity(manifest.stat())!=_manifest_identity(stat):continue
   _check_listing_fresh(root,stat.st_mtime_ns)
   return reviewed
 except (OSError,ValueError,KeyError):pass

 # Wait out publication before deciding the index needs recovery. Keep the
 # shared lock during recovery so samples cannot come from different commits.
 batch=current_review_index(data)
 if batch is not None:return _reviewed_ids(batch)
 try:lock=(root/'review.lock').open('a')
 except FileNotFoundError:return frozenset()
 with lock:
  fcntl.flock(lock,fcntl.LOCK_SH)
  try:return snapshot()[1]
  except (OSError,ValueError,KeyError):
   return _reviewed_ids(read(p,{}) for p in examples.glob('*/review.json'))

def detections(data,before='',limit=100,include_obsolete=False):
 data=Path(data);limit=max(1,min(100,int(limit)))
 reviewed=_listing_reviewed_ids(data)
 boundary=None
 if before:
  value=before.removeprefix('d:')
  if '~' in value:
   stamp,key=value.split('~',1)
   if not stamp.isdigit() or not re.fullmatch('[a-f0-9]{32}',key):raise ValueError('Invalid cursor')
   boundary=(int(stamp),key)
  elif re.fullmatch('[a-f0-9]{32}',value):
   # Older open tabs used ID-only cursors; restart chronological paging.
   boundary=None
  else:raise ValueError('Invalid cursor')
 root=data.parent/'notifications/outbox'
 release=read(root.parent/'active-model-release.json',{})
 cleared_before=read(data/'review-queue-cleared.json',{}).get('cutoff_epoch',float('-inf'))
 from queue_index import ordered
 # One extra index row tells us whether to offer a cursor after a full scan.
 scan_limit=500
 entries=ordered(root,boundary,limit=scan_limit+1)
 rows=[];cursor=None
 for scanned,(stamp,key) in enumerate(entries,1):
  if key not in reviewed:
   row=_detection_row(root,key,release,include_obsolete,cleared_before)
   if row is not None:rows.append(row)
  if len(rows)>=limit or scanned>=scan_limit:
   if scanned<len(entries):cursor=f'{stamp}~{key}'
   break
 return dict(items=rows,total=len(rows) if not before and cursor is None else None,next_cursor=cursor,labels=sorted(LABELS))

def lease_videos(data,keys):
 """Keep actively displayed review sources local; idle tabs expire naturally."""
 if not keys:return
 import fcntl
 from review_cache_io import review_output
 data=Path(data);data.mkdir(exist_ok=True);now=time.time();path=data/'review-leases.json'
 with (data/'review-leases.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  previous=read(path,{})
  leases={k:v for k,v in previous.items() if isinstance(v,(float,int)) and v>now}
  for key in keys:
   if leases.get(key,0)<now+600:leases[key]=now+900
  if leases!=previous:
   with review_output(path) as output:json.dump(leases,output,separators=(',',':'))

def videos(data,before='',limit=100):
 data=Path(data);root=data/'videos';items=[]
 if before and not re.fullmatch('[a-f0-9]{32}',before):raise ValueError('Invalid cursor')
 omitted=read(data/'omitted-videos.json',{});reviewed=read(data/'reviewed-videos.json',{})
 try:
  with os.scandir(root) as entries:keys=sorted([e.name for e in entries if re.fullmatch('[a-f0-9]{32}',e.name) and (not before or e.name<before)],reverse=True)
 except FileNotFoundError:keys=[]
 scanned=0;last=None
 for key in keys:
  scanned+=1;last=key;target=root/key;m=read(target/'video.json',{});sha=m.get('sha256')
  quick=read(target/'quick-frame-review.json',{})
  frame_labeled=any(a.get('id')==quick.get('annotation_id') for a in read(target/'annotations.json',[])) if quick.get('annotation_id') else False
  if not frame_labeled and m and not m.get('media_expired') and sha not in omitted and not reviewed.get(sha,{}).get('completed') and not read(target/'training-excluded.json',{}).get('excluded') and not read(target/'review.json',{}).get('completed') and (target/'source').is_file():
   items.append(dict(kind='video',id=key,title=m.get('name','Recorded video'),image_url='/api/label-queue/video-image?id='+key,review_url='/?view=label&video='+key))
  if len(items)>=limit or scanned>=500:break
 lease_videos(data,[item['id'] for item in items])
 return dict(items=items,next_cursor=last if scanned<len(keys) else None,total=len(items) if not before and scanned==len(keys) else None)

def listing(data,before='',limit=100,source='detections'):
 limit=max(1,min(100,int(limit)))
 if source not in ('all','detections','videos'):raise ValueError('Invalid queue')
 # Legacy URLs also resolve to real detections; full recordings are reviewed separately.
 if before.startswith('v:'):before=''
 result=detections(data,before.removeprefix('d:'),limit)
 if result['next_cursor']:result['next_cursor']='d:'+result['next_cursor']
 result['labels']=sorted(LABELS)
 return result

def video_image(key):
 import lab,io,uuid
 from PIL import Image
 target=lab.video_path(key);meta=lab.read(target/'video.json',{})
 if not meta or not (target/'source').is_file():raise ValueError('Original video unavailable')
 cache=lab.DATA/'queue-thumbnails';cache.mkdir(exist_ok=True);path=cache/(key+'.jpg')
 if not path.exists():
  _,raw=lab.frame_at(target,0)
  with Image.open(io.BytesIO(raw)) as im:
   im.thumbnail((640,640));temp=cache/(key+'-'+uuid.uuid4().hex+'.tmp');im.convert('RGB').save(temp,format='JPEG',quality=85);temp.replace(path)
 return path

def complete_anomalous_detection(data,key,category):
 if category!='anomalous':return
 from email_review import annotation_revision,finish_review
 target=folder(data,key);previous=read(target/'review-completion.json',{})
 if previous.get('completed') and previous.get('annotation_revision')==annotation_revision(data,key):return
 finish_review(data,dict(id=key,completed=True))

def label(data,body):
 if body.get('kind')=='video':raise ValueError('Label a detected object; whole-video frame cards have been retired')
 data=Path(data);key=body['id'];target=folder(data,key);category=canonical_label(body.get('label'));request=body.get('request_id','')
 if category not in LABELS:raise ValueError('Choose a valid category')
 if not re.fullmatch('[a-f0-9]{32}',request):raise ValueError('Invalid request ID')
 message='quick-label:'+request
 existing=read(data/'email-reviews/examples'/key/'review.json',{})
 if existing.get('message_id')==message and existing.get('label')==category:
  complete_anomalous_detection(data,key,category)
  return dict(saved=True,id=key,label=category)
 from email_review import event_reviews
 for r in event_reviews(data,key):
  if not body.get('allow_update') and r.get('event_id')==key and r.get('human_confirmed') and not r.get('deleted'):raise ValueError('This detection has already been reviewed. Open its video to change the label.')
 e=read(target/'event.json',{});path=target/e.get('native_crop','native-object.png')
 if path.is_symlink() or path.resolve().parent!=target.resolve():raise ValueError('Invalid crop')
 try:crop=path.read_bytes()
 except FileNotFoundError:
  from review_crop_recovery import recover
  crop=recover(target,e)
 digest=hashlib.sha256(crop).hexdigest()
 if digest!=e.get('native_crop_sha256'):raise ValueError('Original crop checksum does not match')
 record=dict(schema=1,event_id=key,sample_id=key,message_id=message,reviewed_epoch=time.time(),label=category,human_confirmed=True,source='station_web_review',generation=e['generation'],sequence=e.get('sequence'),pts_seconds=e['pts_seconds'],bounds=e['bounds'],model=e['model'],native_crop_sha256=digest,binary_anomalous=category=='anomalous',multiclass_ready=True,reviewer='station_web_ui',source_color_space=e.get('source_color_space','GRAY'),model_label=canonical_label(e.get('classification')))
 clip=read(target/'review-clip.json',{})
 if 'event_time' in clip:record['review_clip_time']=clip['event_time']
 from review_archive import invalidate_event
 invalidate_event(data,key);store_review(data,record,crop)
 complete_anomalous_detection(data,key,category)
 return dict(saved=True,id=key,label=category)


def clear_backlog(data,cutoff=None):
 # Discover candidates before acquiring the write lock; large library scans
 # must not block classification requests.
 return _clear_backlog(Path(data),cutoff)

def _clear_backlog(data,cutoff=None):
 """Delete unreviewed queue media while preserving human-reviewed evidence."""
 import uuid
 data=Path(data);cutoff=time.time() if cutoff is None else float(cutoff);audit=data/'queue-clear-history'/uuid.uuid4().hex
 audit.mkdir(parents=True)
 from review_queue_visibility import mark
 mark(data,cutoff,audit.name)
 def save(path,value):
  temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
  temporary.write_text(json.dumps(value));temporary.replace(path)
 from review_retention import load_records
 import fcntl
 from backlog_safety import review_stamp, reviewed_events as safe_reviewed_events, bookmark_lease, protected as safety_protected
 def reviewed_events():return safe_reviewed_events(data)
 # An older index may omit a new review, but per-object locking below catches
 # that. Skipping already-known human reviews is conservative and avoids IO.
 known_reviewed={r.get('event_id') for r in read(data/'email-reviews/training-manifest.json',{}).get('examples',[]) if r.get('human_confirmed') and not r.get('deleted')}
 videos_cleared=[];frames_cleared=[];protected=list(known_reviewed);candidates=[]
 for kind,root,name,stamp in [('video',data/'videos','video.json','created'),('detection',data.parent/'notifications/outbox','event.json','created_epoch')]:
  for p,record in load_records(root,name,exclude=known_reviewed if kind=='detection' else ()):
   if re.fullmatch('[a-f0-9]{32}',p.parent.name) and record and record.get(stamp,0)<=cutoff:candidates.append(dict(kind=kind,id=p.parent.name))
 reviews=data/'email-reviews';reviews.mkdir(parents=True,exist_ok=True)
 cached_stamp=object();reviewed=set();manifest=reviews/'training-manifest.json'
 with (audit/'actions.jsonl').open('a') as log:
  for row in candidates:
   with bookmark_lease(data), (reviews/'review.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    current_stamp=review_stamp(data)
    if current_stamp!=cached_stamp:reviewed=reviewed_events();cached_stamp=current_stamp
    key=row['id']
    if safety_protected(data,row):protected.append(key);continue
    if row['kind']=='video':
     target=data/'videos'/key;meta=read(target/'video.json',{});review=read(target/'review.json',{})
     if meta.get('created',0)>cutoff:continue
     if read(target/'annotations.json',[]) or review.get('completed') or review.get('reviewed_at'):
      protected.append(key);continue
     path=target/'training-excluded.json';value=dict(excluded=True,omitted_at=cutoff,reason='User cleared labeling backlog',queue_clear_id=audit.name)
    else:
     target=folder(data,key);event=read(target/'event.json',{})
     if event.get('created_epoch',0)>cutoff:continue
     if key in reviewed:protected.append(key);continue
     # Preserve delivery receipts; dismissing a label task is not a mail action.
     path=target/'label-queue-dismissed.json';value=dict(dismissed=True,epoch=cutoff,reason='User cleared labeling backlog',queue_clear_id=audit.name)
    previous=read(path,None)
    log.write(json.dumps(dict(kind=row['kind'],id=key,path=str(path),previous=previous))+'\n');log.flush()
    save(path,value)
    if not (previous or {}).get('excluded' if row['kind']=='video' else 'dismissed'):(videos_cleared if row['kind']=='video' else frames_cleared).append(key)
 result=dict(videos_cleared=len(videos_cleared),frames_cleared=len(frames_cleared),protected=len(protected),cutoff_epoch=cutoff,audit=str(audit),media_deleted=False)
 from backlog_media import cleanup
 result.update(cleanup(data,audit))
 save(audit/'result.json',result)
 # Shared by both queue APIs, including already-cached and late-indexed rows.
 prior=read(data/'review-queue-cleared.json',{}).get('cutoff_epoch',float('-inf'))
 if cutoff>=prior:save(data/'review-queue-cleared.json',dict(cutoff_epoch=cutoff,audit=str(audit)))
 return result


def label_video_frame(data,body):
 """Save the frame shown by video_image(), without claiming whole-clip review."""
 import lab
 key=lab.checked_id(body['id']);category=canonical_label(body.get('label'));request=body.get('request_id','')
 if category not in LABELS:raise ValueError('Choose a valid category')
 if not re.fullmatch('[a-f0-9]{32}',request):raise ValueError('Invalid request ID')
 if Path(data).resolve()!=lab.DATA.resolve():raise ValueError('Invalid training data root')
 target=lab.video_path(key);aid=hashlib.sha256(('quick-video-frame:'+key+':'+request).encode()).hexdigest()[:32]
 with lab._per_video_lock(lab._REVIEW_LOCKS,target):
  meta=read(target/'video.json',{})
  if not meta or meta.get('media_expired'):raise ValueError('Video is unavailable')
  if read(target/'training-excluded.json',{}).get('excluded') or meta.get('sha256') in read(Path(data)/'omitted-videos.json',{}):raise ValueError('Video is excluded from training')
  existing=read(target/'annotations.json',[])
  previous=next((a for a in existing if a['id']==aid),None)
  if previous and previous['label']!=category:raise ValueError('Request already saved with a different label')
  # The queue thumbnail is frame zero, shown in full at reduced display size.
  # Save its native pixels through the same annotation path as manual review.
  if not previous:lab.annotate(key,0,dict(x=0,y=0,w=1,h=1),category,annotation_id=aid)
  lab.save(target/'quick-frame-review.json',dict(annotation_id=aid,label=category,request_id=request,reviewed_epoch=time.time(),scope='displayed_frame',time=0))
 return dict(saved=True,id=key,label=category,annotation_id=aid,kind='video',scope='displayed_frame')


def _sample_ids(records,requested):
 return tuple(r.get('sample_id',r['event_id']) for r in records if r.get('event_id') in requested)

def _check_manifest_fresh(examples,mtime_ns):
 if examples.stat().st_mtime_ns>mtime_ns:raise ValueError('Stale index')

@lru_cache(maxsize=8)
def _manifest_samples(manifest,mtime_ns,identity,requested):
 # Repeated polls of the same cards only need the sample IDs. Never cache
 # labels, deletions or receipts, and let failed reads retry on the next poll.
 records=_manifest_rows(manifest)
 _check_manifest_fresh(manifest.parent/'examples',mtime_ns)
 return _sample_ids(records,requested)

def review_status(data, items):
 """Reconcile displayed cards against authoritative saved review records."""
 if not isinstance(items,list) or len(items)>500:raise ValueError('Choose at most 500 queue items')
 for item in items:
  if not isinstance(item,dict) or item.get('kind') not in ('video','detection') or not re.fullmatch('[a-f0-9]{32}',str(item.get('id',''))):raise ValueError('Invalid queue item')
 data=Path(data);lease_videos(data,[item['id'] for item in items]);examples=data/'email-reviews/examples';manifest=data/'email-reviews/training-manifest.json'
 requested=frozenset(item['id'] for item in items if item['kind']=='detection')
 try:
  stat=manifest.stat()
  identity=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_ctime_ns)
  _check_manifest_fresh(examples,stat.st_mtime_ns)
  samples=_manifest_samples(manifest,stat.st_mtime_ns,identity,requested)
  _check_manifest_fresh(examples,stat.st_mtime_ns)
 except (OSError,ValueError,KeyError):
  samples=_sample_ids((read(p,{}) for p in examples.glob('*/review.json')),requested)
 reviewed=set();saved_labels={}
 for sample in samples:
  if not re.fullmatch('[a-f0-9]{32}',str(sample)):continue
  current=read(examples/sample/'review.json',{})
  if current.get('human_confirmed') and not current.get('deleted'):
   reviewed.add(current.get('event_id'));saved_labels.setdefault(current.get('event_id'),set()).add(canonical_label(current.get('label')))
 # Also see direct saves that completed while the manifest was being replaced.
 for key in requested:
  current=read(examples/key/'review.json',{})
  if current.get('human_confirmed') and not current.get('deleted'):
   reviewed.add(key);saved_labels.setdefault(key,set()).add(canonical_label(current.get('label')))
 closed=[];confirmed=[];acknowledged=[];pending_diagnostics=[]
 for item in items:
  key=item['id']
  if item['kind']=='detection':done=key in reviewed
  else:
   target=data/'videos'/key;quick=read(target/'quick-frame-review.json',{});meta=read(target/'video.json',{});annotations=read(target/'annotations.json',[])
   done=bool(quick.get('annotation_id') and any(a.get('id')==quick['annotation_id'] for a in annotations)) or read(target/'review.json',{}).get('completed',False) or read(data/'reviewed-videos.json',{}).get(meta.get('sha256'),{}).get('completed',False)
  request=item.get('request_id');pending_label=item.get('pending_label')
  if request and re.fullmatch('[a-f0-9]{32}',str(request)):
   receipt={}
   if item['kind']=='detection':
    audit=hashlib.sha256(('station_web_review:quick-label:'+request).encode()).hexdigest()
    receipt=read(data/'email-reviews/history'/(audit+'.json'),{})
    saved=receipt.get('event_id')==key and canonical_label(receipt.get('label'))==canonical_label(pending_label) and receipt.get('human_confirmed') and not receipt.get('deleted')
   else:
    saved=quick.get('request_id')==request and canonical_label(quick.get('label'))==canonical_label(pending_label)
   if saved:acknowledged.append(dict(id=key,kind=item['kind'],request_id=request))
   pending_diagnostics.append(dict(id=key,kind=item['kind'],request_id=request,pending_label=pending_label,receipt_confirmed=bool(saved),currently_reviewed=bool(done),saved_labels=sorted(v for v in saved_labels.get(key,set()) if isinstance(v,str))))
  # Archived cards are no longer queue work. No save is acknowledged unless
  # a matching annotation or original receipt exists.
  if done or (item['kind']=='video' and meta.get('media_expired')):
   closed.append(item)
   labels=saved_labels.get(key,set()) if item['kind']=='detection' else {canonical_label(a.get('label')) for a in annotations if a.get('id')==quick.get('annotation_id')}
   if len(labels)==1 and next(iter(labels)) in LABELS:confirmed.append(dict(item,label=next(iter(labels))))
 if pending_diagnostics:
  diagnostic=data/'pending-label-diagnostics.json'
  if read(diagnostic,[])!=pending_diagnostics:
   import uuid
   temp=diagnostic.with_suffix('.'+uuid.uuid4().hex+'.tmp');temp.write_text(json.dumps(pending_diagnostics));temp.replace(diagnostic)
 return dict(reviewed=closed,confirmed=confirmed,acknowledged=acknowledged)


def renew_review_leases(data,value):
 """Renew displayed and unsaved detections without touching review labels."""
 keys=value.get('ids')
 if not isinstance(keys,list) or len(keys)>10000:raise ValueError('Invalid review lease list')
 if any(not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key) for key in keys):raise ValueError('Invalid detection ID')
 marks=read(Path(data)/'omitted-objects.json',{}).get('objects',{})
 omitted=[key for key in set(keys) if key in marks]
 active=set(keys)-set(omitted)
 lease_videos(data,active)
 return dict(protected=len(active),expires_in=900,omitted=omitted)
