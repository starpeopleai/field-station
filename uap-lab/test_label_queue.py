import hashlib,io,json,os,tempfile,unittest
from pathlib import Path
from PIL import Image
import unittest.mock
import label_queue
class QueueTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.data=self.root/'lab';self.data.mkdir()
  b=io.BytesIO();Image.new('RGB',(32,32),'white').save(b,format='PNG');self.crop=b.getvalue()
  for i in range(1,4):
   key=f'{i:032x}';p=self.root/'notifications/outbox'/key;p.mkdir(parents=True)
   e=dict(id=key,created_epoch=i,generation='run-abc',sequence=i,pts_seconds=i,bounds=[1,2,32,32],model='model',native_crop='native-object.png',native_crop_sha256=hashlib.sha256(self.crop).hexdigest())
   (p/'event.json').write_text(json.dumps(e));(p/'native-object.png').write_bytes(self.crop);(p/'object.png').write_bytes(self.crop)
 def tearDown(self):self.tmp.cleanup()
 def test_label_is_human_training_data_not_session_completion(self):
  key=f'{3:032x}';body=dict(id=key,label='cloud',request_id='a'*32)
  label_queue.label(self.data,body);label_queue.label(self.data,body)
  r=json.loads((self.data/'email-reviews/examples'/key/'review.json').read_text())
  self.assertTrue(r['human_confirmed']);self.assertEqual(r['source'],'station_web_review');self.assertEqual(r['label'],'not_anomalous')
  self.assertEqual(len(list((self.data/'email-reviews/history').glob('*.json'))),1)
  self.assertFalse((self.root/'notifications/outbox'/key/'review-completion.json').exists())
  self.assertEqual(label_queue.listing(self.data)['total'],2)
  with self.assertRaisesRegex(ValueError,'already been reviewed'):label_queue.label(self.data,dict(body,request_id='b'*32,label='bird'))
 def test_positive_detection_completes_archive_review_idempotently(self):
  from email_review import annotation_revision
  key=f'{3:032x}';body=dict(id=key,label='anomalous',request_id='a'*32)
  label_queue.label(self.data,body)
  path=self.root/'notifications/outbox'/key/'review-completion.json';first=path.read_bytes()
  self.assertEqual(json.loads(first)['annotation_revision'],annotation_revision(self.data,key))
  label_queue.label(self.data,body);self.assertEqual(path.read_bytes(),first)
 def test_recovered_thumbnail_must_match_the_original(self):
  key=f'{3:032x}';folder=self.root/'notifications/outbox'/key
  recovered=folder/'color-native-object.png'
  (folder/'native-object.png').rename(recovered)
  with unittest.mock.patch('review_color.request'):
   self.assertEqual(label_queue.image_path(self.data,key),recovered)
   recovered.write_bytes(b'invalid')
   with self.assertRaisesRegex(ValueError,'Detection image unavailable'):
    label_queue.image_path(self.data,key)
 def test_cursor_does_not_skip_after_labeling(self):
  first=label_queue.listing(self.data,limit=1)
  label_queue.label(self.data,dict(id=first['items'][0]['id'],label='anomalous',request_id='a'*32))
  next_page=label_queue.listing(self.data,before=first['next_cursor'],limit=1)
  self.assertEqual(next_page['items'][0]['id'],f'{2:032x}')
 def test_pages_share_reviewed_ids_but_recheck_delivery_and_manifest_replacement(self):
  root=self.data/'email-reviews';(root/'examples').mkdir(parents=True)
  manifest=root/'training-manifest.json'
  first,second,third=[f'{i:032x}' for i in (1,2,3)]
  def payload(key):
   return json.dumps(dict(examples=[dict(event_id=key,sample_id='a'*32,human_confirmed=True),
                                    dict(event_id=second,human_confirmed=True,deleted=True),
                                    dict(event_id=third,human_confirmed=False)]))
  manifest.write_text(payload(first))
  stamp=manifest.stat().st_mtime_ns
  with unittest.mock.patch.object(label_queue,'read',wraps=label_queue.read) as read:
   page=label_queue.listing(self.data,limit=1)
   self.assertEqual(page['items'][0]['id'],third)
   rest=label_queue.listing(self.data,before=page['next_cursor'])
   self.assertEqual([r['id'] for r in rest['items']],[second])
   (self.root/'notifications/outbox'/third/'delivery.json').write_text('{"state":"expired"}')
   self.assertEqual([r['id'] for r in label_queue.listing(self.data)['items']],[second])
   self.assertEqual(sum(call.args[0]==manifest for call in read.call_args_list),1)
   replacement=manifest.with_suffix('.tmp');replacement.write_text(payload(second))
   os.utime(replacement,ns=(stamp,stamp));replacement.replace(manifest)
   self.assertEqual([r['id'] for r in label_queue.listing(self.data)['items']],[first])
   self.assertEqual(sum(call.args[0]==manifest for call in read.call_args_list),2)

 def _check_warm_pagination(self,restore):
  from email_review import remove_review
  key=f'{3:032x}'
  def save(request):
   label_queue.label(self.data,dict(id=key,label='not_anomalous',request_id=request))
  def remove():
   remove_review(self.data,dict(id=key,sample_id=key))
  save('a'*32)
  if restore:remove()
  warm=label_queue.listing(self.data)
  self.assertEqual(warm['total'],3 if restore else 2)

  # Publish a change to an existing sample after the reader takes its stat.
  manifest=self.data/'email-reviews/training-manifest.json'
  original=Path.stat
  changed=False
  def stat(path,*args,**kwargs):
   nonlocal changed
   result=original(path,*args,**kwargs)
   if path==manifest and not changed:
    changed=True
    if restore:save('b'*32)
    else:remove()
   return result
  with unittest.mock.patch.object(Path,'stat',stat):
   page=label_queue.listing(self.data,limit=1)
  self.assertTrue(changed)
  ids=[]
  for _ in range(3):
   ids.extend(row['id'] for row in page['items'])
   if not page['next_cursor']:break
   page=label_queue.listing(self.data,before=page['next_cursor'],limit=1)
  else:self.fail('Pagination did not finish')
  self.assertEqual(ids,[f'{i:032x}' for i in ((2,1) if restore else (3,2,1))])

 def test_warm_pagination_during_review_removal(self):
  self._check_warm_pagination(restore=False)

 def test_warm_pagination_during_review_restoration(self):
  self._check_warm_pagination(restore=True)

 def _check_interrupted_publication(self,journal,restore,mode):
  import fcntl
  from email_training import store_review
  data=self.root/f'{journal}-{restore}-{mode}';root=data/'email-reviews'
  manifest=root/'training-manifest.json';pending=root/'pending-index'
  if journal:
   pending.mkdir(parents=True);(pending/'enabled').touch()
  item=dict(kind='detection',id=f'{3:032x}');sample='a'*32
  def save(stamp,deleted):
   row=dict(event_id=item['id'],sample_id=sample,reviewed_epoch=stamp,source='test',
            message_id=str(stamp),human_confirmed=True,label='not_anomalous',deleted=deleted)
   store_review(data,row,self.crop)
  save(1,restore)
  original=manifest.read_bytes();stamp=manifest.stat().st_mtime_ns
  replace=Path.replace
  def interrupt(path,target):
   if target==manifest:raise OSError('publication interrupted')
   return replace(path,target)
  def update():
   with unittest.mock.patch.object(Path,'replace',interrupt),self.assertRaisesRegex(OSError,'publication interrupted'):
    save(2,not restore)
   self.assertEqual(len(list((root/'history').glob('*.json'))),2)
   # Isolate each recovery signal, even on filesystems with coarse timestamps.
   receipt_stamp=stamp if journal else stamp+10**9
   os.utime(root/'history',ns=(receipt_stamp,receipt_stamp))
  if mode=='warm':
   self.assertEqual(label_queue.listing(data)['total'],3 if restore else 2)
   update()
  read=label_queue.read;first=True;locked=[]
  def during_read(path,default=None):
   nonlocal first
   if path==manifest and first and mode!='warm':
    first=False
    update()
    if mode=='retry':return default  # read() on a transient I/O failure
   if path.name=='review.json':
    with (root/'review.lock').open('a') as lock:
     try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
     except BlockingIOError:locked.append(path)
   return read(path,default)
  with unittest.mock.patch.object(label_queue,'read',during_read):
   page=label_queue.listing(data)
  status=label_queue.review_status(data,[item])
  self.assertEqual(status['reviewed'],[item] if restore else [])
  self.assertEqual(item['id'] in [r['id'] for r in page['items']],not status['reviewed'])
  self.assertIn(root/'examples'/sample/'review.json',locked)
  self.assertEqual(manifest.read_bytes(),original)
  self.assertEqual((pending/(sample+'.json')).exists(),journal)

 def test_interrupted_publication(self):
  for mode in ('retry','warm','during'):
   for journal in (False,True):
    for restore in (False,True):
     with self.subTest(mode=mode,journal=journal,restore=restore):
      self._check_interrupted_publication(journal,restore,mode)

 def test_malformed_manifest_recovers_authoritative_review(self):
  root=self.data/'email-reviews';manifest=root/'training-manifest.json'
  item=dict(kind='detection',id=f'{3:032x}')
  record=dict(event_id=item['id'],sample_id='a'*32,human_confirmed=True,label='anomalous')
  folder=root/'examples'/record['sample_id'];folder.mkdir(parents=True)
  (folder/'review.json').write_text(json.dumps(record))
  for value in (None,[],dict(examples=None),dict(examples={}),dict(examples=[None]),dict(examples=[dict(event_id=[])])):
   with self.subTest(value=value):
    manifest.write_text(json.dumps(value))
    self.assertEqual([r['id'] for r in label_queue.listing(self.data)['items']],[f'{i:032x}' for i in (2,1)])
    self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='anomalous')])

 def test_repeated_publication_keeps_two_samples_in_one_snapshot(self):
  import fcntl
  from concurrent.futures import ThreadPoolExecutor
  from email_training import store_review
  key=f'{3:032x}';root=self.data/'email-reviews';manifest=root/'training-manifest.json'
  def save(sample,stamp,deleted=False):
   record=dict(event_id=key,sample_id=sample,reviewed_epoch=stamp,source='test',
               message_id=str(stamp),human_confirmed=True,label='not_anomalous',deleted=deleted)
   store_review(self.data,record,self.crop)
  save('a'*32,1);save('b'*32,2)
  first,second=[p.parent.name for p in (root/'examples').glob('*/review.json')]
  original=label_queue.read;reads=[]
  def read(path,default=None):
   result=original(path,default)
   if path==manifest:
    reads.append(path)
    # Invalidate both optimistic reads while keeping the second sample active.
    if len(reads)==1:writer.submit(save,first,3,True).result(timeout=5)
    if len(reads)==2:writer.submit(save,second,4).result(timeout=5)
    if len(reads)==3:
     with (root/'review.lock').open('a') as lock,self.assertRaises(BlockingIOError):
      fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
   elif path.name=='review.json':
    reads.append(path)
    if path.parent.name==first:
     # An unlocked scan sees both deleted, though no publication says so.
     writer.submit(save,first,5).result(timeout=5)
     writer.submit(save,second,6,True).result(timeout=5)
   return result
  with ThreadPoolExecutor(max_workers=1) as writer,unittest.mock.patch.object(label_queue,'read',read):
   page=label_queue.listing(self.data)
  self.assertEqual([row['id'] for row in page['items']],[f'{i:032x}' for i in (2,1)])
  self.assertLessEqual(len(reads),3)
  self.assertEqual(set(reads),{manifest})

 def test_listing_retries_failed_manifest_and_bypasses_cache_for_newer_examples(self):
  root=self.data/'email-reviews';examples=root/'examples';manifest=root/'training-manifest.json'
  key=f'{3:032x}';folder=examples/key;folder.mkdir(parents=True)
  record=dict(event_id=key,human_confirmed=True)
  manifest.write_text(json.dumps(dict(examples=[record])))
  original=label_queue.read
  def failed(path,default=None):
   return default if path==manifest else original(path,default)
  with unittest.mock.patch.object(label_queue,'read',side_effect=failed):
   self.assertEqual(label_queue.listing(self.data)['total'],3)
  self.assertEqual(label_queue.listing(self.data)['total'],2)
  stamp=manifest.stat().st_mtime_ns+10**9
  os.utime(examples,ns=(stamp,stamp))
  self.assertEqual(label_queue.listing(self.data)['total'],3)
  (folder/'review.json').write_text(json.dumps(record))
  self.assertEqual(label_queue.listing(self.data)['total'],2)

 def test_listing_notices_review_saved_during_manifest_read(self):
  root=self.data/'email-reviews';examples=root/'examples';manifest=root/'training-manifest.json'
  examples.mkdir(parents=True);manifest.write_text('{"examples":[]}')
  key=f'{3:032x}';original=label_queue.read
  def save_during_read(path,default=None):
   result=original(path,default)
   if path==manifest:
    folder=examples/('a'*32);folder.mkdir()
    (folder/'review.json').write_text(json.dumps(dict(event_id=key,human_confirmed=True)))
    stamp=manifest.stat().st_mtime_ns+10**9
    os.utime(examples,ns=(stamp,stamp))
   return result
  with unittest.mock.patch.object(label_queue,'read',side_effect=save_during_read):
   self.assertNotIn(key,[row['id'] for row in label_queue.listing(self.data)['items']])

 def test_queue_reads_each_candidate_file_once_per_request(self):
  hidden,visible,expired=[self.root/'notifications/outbox'/f'{i:032x}' for i in (1,2,3)]
  def set_review_only(target,value):
   path=target/'event.json'
   event=json.loads(path.read_text())
   event['review_only']=value
   path.write_text(json.dumps(event))
  for target in (hidden,visible):
   (target/'delivery.json').write_text('{"state":"suppressed"}')
   set_review_only(target,target==visible)
  (expired/'delivery.json').write_text('{"state":"expired"}')
  with unittest.mock.patch.object(label_queue,'read',wraps=label_queue.read) as read:
   page=label_queue.listing(self.data)
  self.assertEqual([row['id'] for row in page['items']],[visible.name])
  paths=[call.args[0] for call in read.call_args_list]
  for target in (hidden,visible,expired):
   self.assertEqual(paths.count(target/'delivery.json'),1)
   self.assertEqual(paths.count(target/'event.json'),0 if target==expired else 1)
  (visible/'delivery.json').write_text('{"state":"cancelled"}')
  set_review_only(hidden,True)
  self.assertEqual([row['id'] for row in label_queue.listing(self.data)['items']],[hidden.name])
 def test_retired_structures_cannot_be_selected_or_saved(self):
  choices=set(label_queue.listing(self.data)['labels'])
  self.assertFalse({'house','antenna','telephone_pole','background'}&choices)
  self.assertTrue(choices=={'anomalous','not_anomalous'})
  for category in ('house','antenna','telephone_pole','building/structure','tree','landscape','mountain'):
   with self.subTest(category=category),self.assertRaises(ValueError):
    label_queue.label(self.data,dict(id=f'{1:032x}',label=category,request_id='a'*32))
  self.assertTrue(label_queue.label(self.data,dict(id=f'{1:032x}',label='vehicle',request_id='a'*32))['saved'])
 def test_mountain_is_retired(self):
  with self.assertRaises(ValueError):label_queue.label(self.data,dict(id=f'{1:032x}',label='mountain',request_id='a'*32))
 def test_historical_backlog_scan_is_bounded(self):
  for i in range(100,701):
   folder=self.root/'notifications/outbox'/f'{i:032x}';folder.mkdir()
   (folder/'event.json').write_text('{}');(folder/'delivery.json').write_text('{"state":"cancelled"}')
  first=label_queue.listing(self.data)
  self.assertEqual(first['items'],[]);self.assertIsNotNone(first['next_cursor'])
  second=label_queue.listing(self.data,before=first['next_cursor'])
  self.assertEqual(len(second['items']),3);self.assertIsNone(second['next_cursor'])
 def test_queue_scan_uses_one_lookahead_and_resumes_with_tied_timestamps(self):
  import queue_index
  from contextlib import closing
  root=self.root/'notifications/outbox'
  stamp=1700000000000000123
  with closing(queue_index.connect(root)) as db, db:
   db.executemany('INSERT INTO entries VALUES (?,?)',((f'{i:032x}',stamp) for i in range(1,503)))
  self.assertEqual(queue_index.ordered(root,limit=1),[(stamp,f'{502:032x}')])
  self.assertEqual(queue_index.ordered(root,(stamp,f'{502:032x}'),limit=1),[(stamp,f'{501:032x}')])
  # Only the oldest two detections are still actionable.
  reviews=self.data/'email-reviews';(reviews/'examples').mkdir(parents=True)
  records=[dict(event_id=f'{i:032x}',human_confirmed=True) for i in range(3,503)]
  (reviews/'training-manifest.json').write_text(json.dumps(dict(examples=records)))
  with unittest.mock.patch.object(queue_index,'ordered',wraps=queue_index.ordered) as ordered:
   first=label_queue.listing(self.data)
   ordered.assert_called_once_with(root,None,limit=501)
  self.assertEqual(first['items'],[])
  self.assertEqual(first['next_cursor'],f'd:{stamp}~{3:032x}')
  second=label_queue.listing(self.data,before=first['next_cursor'])
  self.assertEqual([r['id'] for r in second['items']],[f'{2:032x}',f'{1:032x}'])
  self.assertIsNone(second['next_cursor'])
  # Exactly 500 remaining entries must not produce a phantom page.
  exact=label_queue.listing(self.data,before=f'd:{stamp}~{501:032x}')
  self.assertEqual(exact,second)
  self.assertEqual(len(queue_index.ordered(root)),502)
 def test_unified_queue_includes_only_actionable_videos(self):
  for i in range(10,14):
   folder=self.data/'videos'/f'{i:032x}';folder.mkdir(parents=True)
   (folder/'video.json').write_text(json.dumps(dict(id=folder.name,name='Recorded clip',sha256=str(i),media_expired=i==13)))
   (folder/'source').write_bytes(b'video')
   (folder/'review.json').write_text(json.dumps(dict(completed=i==11)))
   (folder/'training-excluded.json').write_text(json.dumps(dict(excluded=i==12)))
  first=label_queue.listing(self.data,limit=3)
  self.assertIsNone(first['next_cursor'])
  self.assertTrue(all(r['kind']=='detection' for r in first['items']))
  for source in ('all','videos','detections'):
   self.assertEqual(len(label_queue.listing(self.data,source=source)['items']),3)
   self.assertTrue(all(r['kind']=='detection' for r in label_queue.listing(self.data,source=source)['items']))
 def test_clear_backlog_links_frames_and_videos_preserves_reviews(self):
  reviewed=f'{3:032x}';label_queue.label(self.data,dict(id=reviewed,label='bird',request_id='a'*32))
  delivery=self.root/'notifications/outbox'/f'{1:032x}'/'delivery.json';delivery.write_text('{"state":"accepted_by_mail"}')
  for i in (10,11):
   p=self.data/'videos'/f'{i:032x}';p.mkdir(parents=True)
   (p/'video.json').write_text(json.dumps(dict(id=p.name,sha256=str(i),created=0)))
   (p/'source').write_bytes(b'original')
   if i==11:(p/'annotations.json').write_text('[{"label":"bird"}]')
  before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
  result=label_queue.clear_backlog(self.data)
  self.assertEqual(result['frames_cleared'],2);self.assertEqual(result['videos_cleared'],1);self.assertEqual(result['protected'],2)
  remaining=label_queue.listing(self.data)
  self.assertEqual(remaining['items'],[])
  self.assertFalse((delivery.parent/'native-object.png').exists())
  self.assertFalse((self.data/'videos'/f'{10:032x}'/'source').exists())
  self.assertTrue(all(p.read_bytes()==raw for p,raw in before.items() if reviewed in p.parts or f'{11:032x}' in p.parts))
  self.assertGreater(result['media_bytes_deleted'],0)
  again=label_queue.clear_backlog(self.data);self.assertEqual(again['frames_cleared'],0);self.assertEqual(again['videos_cleared'],0)
 def test_clear_preserves_starred_and_manual_queue_items(self):
  root=self.root/'notifications/outbox';star=f'{1:032x}';manual=f'{2:032x}'
  (self.data/'starred-objects.json').write_text(json.dumps({'objects':{f'review:{star}:{star}':{}}}))
  event=root/manual/'event.json';value=json.loads(event.read_text());value.update(kind='manual_recording',manual_session_id='session');event.write_text(json.dumps(value))
  result=label_queue.clear_backlog(self.data)
  self.assertEqual(result['frames_cleared'],1)
  for key in (star,manual):
   self.assertTrue((root/key/'native-object.png').exists())
   self.assertFalse((root/key/'label-queue-dismissed.json').exists())

 def test_media_cleanup_rechecks_reviews_and_active_producer(self):
  from backlog_media import cleanup
  root=self.root/'notifications/outbox';key=f'{1:032x}'
  state=root/'producer-state.json';state.write_text(json.dumps(dict(groups=[dict(id=key)])))
  result=label_queue.clear_backlog(self.data)
  self.assertEqual(result['media_deferred'],1)
  self.assertTrue((root/key/'native-object.png').exists())
  # A human review saved after the clear must protect its media on retries.
  label_queue.label(self.data,dict(id=key,label='not_anomalous',request_id='c'*32))
  state.write_text('{"groups":[]}')
  retry=cleanup(self.data,result['audit'])
  self.assertEqual(retry['media_protected'],1)
  self.assertEqual(retry['media_files_deleted'],0)
  self.assertTrue((root/key/'native-object.png').exists())
 def test_media_cleanup_never_follows_links_to_shared_originals(self):
  root=self.root/'notifications/outbox';key=f'{1:032x}'
  original=self.root/'original.mp4';original.write_bytes(b'shared original')
  (root/key/'clip.mp4').symlink_to(original)
  result=label_queue.clear_backlog(self.data)
  self.assertEqual(result['media_deferred'],1)
  self.assertEqual(original.read_bytes(),b'shared original')
 def test_invalid_labels_tampering_and_expired_backlog(self):
  key=f'{1:032x}';body=dict(id=key,label='made_up',request_id='a'*32)
  with self.assertRaises(ValueError):label_queue.label(self.data,body)
  path=self.root/'notifications/outbox'/key;(path/'native-object.png').write_bytes(b'tampered')
  with self.assertRaisesRegex(ValueError,'checksum'):label_queue.label(self.data,dict(body,label='bird'))
  (path/'delivery.json').write_text('{"state":"cancelled"}');self.assertEqual(label_queue.listing(self.data)['total'],2)
  with self.assertRaises(ValueError):label_queue.image_path(self.data,'../escape')


 def test_release_hides_old_detections_without_deleting_review_evidence(self):
  marker=self.root/'notifications/active-model-release.json'
  marker.write_text(json.dumps(dict(state='deployed',health_verified=True,version='new',deployed_epoch=2)))
  self.assertEqual([r['id'] for r in label_queue.detections(self.data)['items']],[f'{3:032x}'])
  self.assertTrue((self.root/'notifications/outbox'/f'{1:032x}'/'native-object.png').exists())
  # An old emailed review remains labelable even after leaving the fresh queue.
  self.assertTrue(label_queue.label(self.data,dict(id=f'{1:032x}',label='bird',request_id='a'*32))['saved'])

 def test_landscape_is_retired(self):
  with self.assertRaises(ValueError):label_queue.label(self.data,dict(id=f'{1:032x}',label='landscape',request_id='a'*32))

 def test_new_model_does_not_hide_candidates_younger_than_48_hours(self):
  import time
  now=time.time();key=f'{1:032x}';path=self.root/'notifications/outbox'/key/'event.json'
  event=json.loads(path.read_text());event['created_epoch']=now-3600;path.write_text(json.dumps(event))
  marker=self.root/'notifications/active-model-release.json';marker.write_text(json.dumps(dict(state='deployed',health_verified=True,version='new',deployed_epoch=now)))
  self.assertIn(key,[r['id'] for r in label_queue.detections(self.data)['items']])
  marker.write_text(json.dumps(dict(state='deployed',health_verified=True,version='new',deployed_epoch=now,clear_candidate_backlog=True)))
  self.assertNotIn(key,[r['id'] for r in label_queue.detections(self.data)['items']])

 def test_recently_emailed_candidate_sorts_first_even_with_small_random_id(self):
  import os,time
  first=self.root/'notifications/outbox'/f'{1:032x}'
  (first/'delivery.json').write_text(json.dumps({'state':'accepted_by_mail'}))
  future=time.time()+5;os.utime(first,(future,future))
  result=label_queue.detections(self.data,limit=1)
  self.assertEqual(result['items'][0]['id'],f'{1:032x}')
  second=label_queue.detections(self.data,before=result['next_cursor'],limit=1)
  self.assertEqual(second['items'][0]['id'],f'{3:032x}')

 def test_reconcile_reads_saved_labels_even_when_manifest_is_stale(self):
  key=f'{3:032x}';body=dict(id=key,label='cloud',request_id='a'*32)
  label_queue.label(self.data,body)
  item=dict(id=key,kind='detection')
  self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[item])
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='not_anomalous')])
  path=self.data/'email-reviews/examples'/key/'review.json';row=json.loads(path.read_text());row['deleted']=True;path.write_text(json.dumps(row))
  self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[])

 def test_status_reuses_only_sample_ids_and_reads_live_reviews_and_receipts(self):
  root=self.data/'email-reviews';manifest=root/'training-manifest.json'
  first=dict(id='a'*32,kind='detection',request_id='d'*32,pending_label='anomalous')
  second=dict(id='b'*32,kind='detection')
  record=dict(event_id=first['id'],sample_id='c'*32,human_confirmed=True,label='cloud')
  path=root/'examples'/record['sample_id']/'review.json';path.parent.mkdir(parents=True)
  path.write_text(json.dumps(record))
  direct=root/'examples'/second['id']/'review.json';direct.parent.mkdir()
  manifest.write_text(json.dumps(dict(examples=[record])))
  with unittest.mock.patch.object(label_queue,'read',wraps=label_queue.read) as read:
   status=label_queue.review_status(self.data,[first,second])
   self.assertEqual(status,dict(reviewed=[first],confirmed=[dict(first,label='not_anomalous')],acknowledged=[]))
   updated=dict(record,label='anomalous');path.write_text(json.dumps(updated))
   direct.write_text(json.dumps(dict(event_id=second['id'],label='bird',human_confirmed=True)))
   digest=hashlib.sha256(('station_web_review:quick-label:'+first['request_id']).encode()).hexdigest()
   (root/'history').mkdir();(root/'history'/(digest+'.json')).write_text(json.dumps(updated))
   status=label_queue.review_status(self.data,[second,first])
   self.assertEqual(status['confirmed'],[dict(second,label='not_anomalous'),dict(first,label='anomalous')])
   self.assertEqual(status['acknowledged'],[dict(id=first['id'],kind='detection',request_id=first['request_id'])])
   path.write_text(json.dumps(dict(updated,deleted=True)))
   self.assertEqual(label_queue.review_status(self.data,[first,second])['reviewed'],[second])
   self.assertEqual(sum(call.args[0]==manifest for call in read.call_args_list),1)

 def test_status_invalidates_replaced_manifest_and_discovers_unindexed_samples(self):
  root=self.data/'email-reviews';manifest=root/'training-manifest.json';examples=root/'examples'
  item=dict(id='a'*32,kind='detection')
  def sample(key,label):
   record=dict(event_id=item['id'],sample_id=key*32,label=label,human_confirmed=True)
   folder=examples/record['sample_id'];folder.mkdir(parents=True)
   (folder/'review.json').write_text(json.dumps(record))
   return json.dumps(dict(examples=[dict(event_id=item['id'],sample_id=record['sample_id'])]))
  old=sample('b','anomalous');new=sample('c','bird')
  manifest.write_text(old);stamp=manifest.stat().st_mtime_ns
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='anomalous')])
  replacement=manifest.with_suffix('.tmp');replacement.write_text(new)
  os.utime(replacement,ns=(stamp,stamp));replacement.replace(manifest)
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='not_anomalous')])
  # A newer examples directory forces recovery even with a warm manifest.
  os.utime(examples,ns=(stamp+10**9,stamp+10**9))
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[])
  (examples/('b'*32)/'review.json').unlink()
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='not_anomalous')])

 def test_status_recovers_reviews_and_receipts_from_malformed_stale_index(self):
  root=self.data/'email-reviews';manifest=root/'training-manifest.json';examples=root/'examples'
  item=dict(id='a'*32,kind='detection',request_id='b'*32,pending_label='cloud')
  # A distinct sample ID requires recovery, even with the direct-save lookup.
  record=dict(event_id=item['id'],sample_id='c'*32,human_confirmed=True,label='not_anomalous')
  path=examples/record['sample_id']/'review.json';path.parent.mkdir(parents=True)
  path.write_text(json.dumps(record))
  digest=hashlib.sha256(('station_web_review:quick-label:'+item['request_id']).encode()).hexdigest()
  (root/'history').mkdir();(root/'history'/(digest+'.json')).write_text(json.dumps(record))
  stamp=examples.stat().st_mtime_ns-10**9
  for rows in ([None],None,[dict(event_id=[])]):
   with self.subTest(rows=rows):
    manifest.write_text(json.dumps(dict(examples=rows)))
    os.utime(manifest,ns=(stamp,stamp))
    status=label_queue.review_status(self.data,[item])
    self.assertEqual(status,dict(reviewed=[item],confirmed=[dict(item,label='not_anomalous')],
                                 acknowledged=[dict(id=item['id'],kind='detection',request_id=item['request_id'])]))

 def test_status_recovers_sample_saved_during_manifest_read(self):
  item=dict(id='a'*32,kind='detection',request_id='b'*32,pending_label='anomalous')
  record=dict(event_id=item['id'],sample_id='c'*32,human_confirmed=True,label='anomalous')
  digest=hashlib.sha256(('station_web_review:quick-label:'+item['request_id']).encode()).hexdigest()
  expected=dict(reviewed=[item],confirmed=[dict(item,label='anomalous')],
                acknowledged=[dict(id=item['id'],kind='detection',request_id=item['request_id'])])
  original=label_queue.read
  def save_during_read(path,default=None):
   value=original(path,default)
   if path==manifest:
    # Publish the review and receipt before the writer replaces the manifest.
    folder=examples/record['sample_id'];folder.mkdir()
    (folder/'review.json').write_text(json.dumps(record))
    (root/'history').mkdir();(root/'history'/(digest+'.json')).write_text(json.dumps(record))
    stamp=manifest.stat().st_mtime_ns+10**9
    os.utime(examples,ns=(stamp,stamp))
   return value
  for i,rows in enumerate(([],[None],None,[dict(event_id=[])])):
   with self.subTest(rows=rows):
    data=self.data/str(i);root=data/'email-reviews';manifest=root/'training-manifest.json';examples=root/'examples'
    examples.mkdir(parents=True);manifest.write_text(json.dumps(dict(examples=rows)))
    with unittest.mock.patch.object(label_queue,'read',side_effect=save_during_read):
     self.assertEqual(label_queue.review_status(data,[item]),expected)

 def test_status_retries_unreadable_manifest_and_matches_only_requested_events(self):
  root=self.data/'email-reviews';manifest=root/'training-manifest.json'
  item=dict(id='a'*32,kind='detection')
  record=dict(event_id=item['id'],sample_id='b'*32,label='bird',human_confirmed=True)
  path=root/'examples'/record['sample_id']/'review.json';path.parent.mkdir(parents=True)
  path.write_text(json.dumps(record));manifest.write_text(json.dumps(dict(examples=[record])))
  self.assertEqual(label_queue.review_status(self.data,[dict(item,id='c'*32)])['reviewed'],[])
  original=label_queue.read
  def fail_manifest(path,default=None):
   return default if path==manifest else original(path,default)
  with unittest.mock.patch.object(label_queue,'read',side_effect=fail_manifest):
   self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[item])
  with unittest.mock.patch.object(Path,'glob',side_effect=AssertionError('Unexpected recovery scan')):
   self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[item])

 def test_reconcile_quick_video_review_and_undo(self):
  key='a'*32;target=self.data/'videos'/key;target.mkdir(parents=True)
  (target/'video.json').write_text('{"sha256":"video"}')
  (target/'quick-frame-review.json').write_text('{"annotation_id":"saved"}')
  (target/'annotations.json').write_text('[{"id":"saved","label":"cloud"}]')
  item=dict(id=key,kind='video')
  self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[item])
  self.assertEqual(label_queue.review_status(self.data,[item])['confirmed'],[dict(item,label='not_anomalous')])
  (target/'annotations.json').write_text('[]')
  self.assertEqual(label_queue.review_status(self.data,[item])['reviewed'],[])

 def test_original_receipt_acknowledges_retry_after_later_label_deletion(self):
  key=f'{3:032x}';body=dict(id=key,label='cloud',request_id='b'*32)
  label_queue.label(self.data,body)
  path=self.data/'email-reviews/examples'/key/'review.json';row=json.loads(path.read_text());row['deleted']=True;path.write_text(json.dumps(row))
  item=dict(id=key,kind='detection',request_id=body['request_id'],pending_label='cloud')
  status=label_queue.review_status(self.data,[item])
  self.assertEqual(status['confirmed'],[])
  self.assertEqual(status['acknowledged'],[dict(id=key,kind='detection',request_id=body['request_id'])])
  self.assertTrue(json.loads(path.read_text())['deleted'])
  item['pending_label']='anomalous';self.assertEqual(label_queue.review_status(self.data,[item])['acknowledged'],[])

 def test_reviewed_page_renews_video_source_lease(self):
  key='a'*32
  label_queue.review_status(self.data,[dict(id=key,kind='video')])
  leases=json.loads((self.data/'review-leases.json').read_text())
  self.assertGreater(leases[key],label_queue.time.time()+800)

 def test_archived_unreviewed_video_closes_card_without_acknowledging_save(self):
  key='a'*32;folder=self.data/'videos'/key;folder.mkdir(parents=True)
  (folder/'video.json').write_text('{"media_expired":true}')
  item=dict(id=key,kind='video',request_id='b'*32,pending_label='cloud')
  status=label_queue.review_status(self.data,[item])
  self.assertEqual(status['reviewed'],[item]);self.assertEqual(status['confirmed'],[]);self.assertEqual(status['acknowledged'],[])
