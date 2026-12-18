import json,tempfile,unittest
from pathlib import Path
from manual_recordings import listing

class ManualRecordingsTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.root=Path(self.temp.name);self.data=self.root/'lab';self.station=self.root/'station'
  (self.data/'live').mkdir(parents=True);(self.station/'sessions').mkdir(parents=True)
  self.records=[]
 def add(self,sid,state='completed',playback='completed',origin='manual'):
  folder=self.station/'sessions'/sid;folder.mkdir()
  self.records.append(dict(session_id=sid,created=len(self.records)))
  (self.data/'live/manual-sessions.json').write_text(json.dumps(self.records))
  (folder/'manifest.json').write_text(json.dumps(dict(id=sid,state=state,capture_origin=origin,started_epoch=len(self.records),elapsed_seconds=12,video_playback={'state':playback})))
  if playback=='completed':(folder/'video.mp4').write_bytes(b'video')
  return folder
 def test_ready_preparing_active_are_all_listed_without_training_labels(self):
  self.add('20261109T055133Z-704e15')
  self.add('20261109T055847Z-dbe797',playback='processing')
  self.add('20261109T061521Z-5f76f6',state='recording',playback='queued')
  result=listing(self.data,self.station)
  self.assertEqual([r['state'] for r in result['items']],['recording','preparing','ready'])
  self.assertIsNone(result['items'][0]['video_url']);self.assertIsNone(result['items'][1]['video_url'])
  self.assertIn('video.mp4',result['items'][2]['video_url'])
  self.assertTrue(all(r['label'] is None and not r['human_reviewed'] for r in result['items']))
  self.assertFalse((self.data/'email-reviews').exists())
 def test_approval_and_verified_archive_only(self):
  sid='20261109T055133Z-704e15';folder=self.add(sid)
  (folder/'manual-archive-approval.json').write_text(json.dumps(dict(session_id=sid,human_confirmed=True,classification='anomalous',upload_requested=True)))
  receipt=folder/'manual-internet-archive.json'
  for state in ['uploading','verified']:
   receipt.write_text(json.dumps(dict(state=state,url='https://archive.org/details/test-recording')))
   row=listing(self.data,self.station)['items'][0]
   self.assertEqual(row['label'],'anomalous');self.assertTrue(row['human_reviewed'])
   self.assertEqual(bool(row['archive_url']),state=='verified')
 def test_manifest_archive_precedence_and_public_fields(self):
  sid='20261109T055133Z-704e15';folder=self.add(sid)
  path=folder/'manifest.json';manifest=json.loads(path.read_text())
  (folder/'manual-internet-archive.json').write_text(json.dumps(
   dict(state='verified',url='https://archive.org/details/receipt')))
  job=self.station/'manual-archive-uploads'/sid/'job.json'
  job.parent.mkdir(parents=True);job.write_text('{"state":"uploading"}')
  original=listing(self.data,self.station)['items'][0]
  self.assertEqual(original['upload_state'],'uploading')
  self.assertEqual(original['archive_url'],'https://archive.org/details/receipt')
  manifest['internet_archive']=dict(state='cleaned',verified_at=11,
   url='https://archive.org/details/manifest',files=['internal'])
  path.write_text(json.dumps(manifest))
  self.assertEqual(listing(self.data,self.station)['items'][0],
                   dict(original,upload_state='cleaned',archive_url='https://archive.org/details/manifest'))
  manifest['internet_archive']['url']='https://example.invalid/details/manifest'
  path.write_text(json.dumps(manifest))
  self.assertIsNone(listing(self.data,self.station)['items'][0]['archive_url'])
 def test_pin_moves_older_recording_across_pages_and_unpin_restores_order(self):
  from review_pins import update
  ids=['20261109T055133Z-704e15','20261109T055847Z-dbe797','20261109T061521Z-5f76f6']
  for sid in ids:self.add(sid)
  key='manual:'+ids[0]
  update(self.data,dict(id=key,pinned=True))
  first=listing(self.data,self.station,limit=1)
  second=listing(self.data,self.station,before=first['next_cursor'],limit=2)
  self.assertEqual([r['session_id'] for r in first['items']+second['items']],[ids[0],ids[2],ids[1]])
  update(self.data,dict(id=key,pinned=False))
  self.assertEqual([r['session_id'] for r in listing(self.data,self.station)['items']],ids[::-1])
 def test_cursor_and_nonmanual_exclusion(self):
  self.add('20261109T055133Z-704e15');self.add('20261109T055847Z-dbe797')
  self.add('20261109T061521Z-5f76f6',origin='provisional_motion')
  first=listing(self.data,self.station,limit=1)
  second=listing(self.data,self.station,before=first['next_cursor'],limit=1)
  self.assertEqual(first['total'],2);self.assertNotEqual(first['items'][0]['id'],second['items'][0]['id'])
  self.assertIsNone(second['next_cursor'])
 def test_only_selected_cards_read_details_after_filter_pins_and_cursor(self):
  import manual_recordings
  from unittest.mock import patch
  ids=[f'20261109T055133Z-{i:06x}' for i in range(5)]
  folders=[self.add(sid) for sid in ids]
  (self.data/'review-pins.json').write_text(json.dumps({'manual:'+ids[1]:9}))
  # Tie the two unpinned recordings inside the last included second.
  for folder in folders[2:4]:
   path=folder/'manifest.json'
   path.write_text(json.dumps(dict(json.loads(path.read_text()),started_epoch=4.75)))
  def page(before=''):
   return listing(self.data,self.station,before,1,captured_from=2,captured_to=4)
  first=page()
  self.assertEqual(first['items'][0]['session_id'],ids[1])
  self.assertEqual(first['items'][0]['pinned_at'],9)
  with patch.object(manual_recordings,'read',wraps=manual_recordings.read) as read:
   second=page(first['next_cursor'])
  self.assertEqual(second['total'],3)
  self.assertEqual(second['counts'],{'manual_recordings':3})
  self.assertEqual(second['items'][0]['session_id'],ids[3])
  self.assertEqual(second['items'][0]['created'],4.75)
  self.assertCountEqual([call.args[0] for call in read.call_args_list],
   [self.data/'live/manual-sessions.json']+[folder/'manifest.json' for folder in folders]+
   [folders[3]/'manual-archive-approval.json',folders[3]/'manual-internet-archive.json',
    self.station.resolve()/'manual-archive-uploads'/ids[3]/'job.json'])
  (folders[3]/'video.mp4').unlink()
  (folders[3]/'manual-archive-approval.json').write_text(json.dumps(
   dict(session_id=ids[3],human_confirmed=True,classification='not_anomalous')))
  updated=page(first['next_cursor'])['items'][0]
  self.assertIsNone(updated['video_url'])
  self.assertEqual(updated['label'],'not_anomalous')
  last=page(second['next_cursor'])
  self.assertEqual(last['items'][0]['session_id'],ids[2])
  self.assertIsNone(last['next_cursor'])
 def test_removed_manifest_and_invalid_ids_are_not_links(self):
  self.records=[{'session_id':'../../secret'},{'session_id':'20261109T055133Z-704e15'}]
  (self.data/'live/manual-sessions.json').write_text(json.dumps(self.records))
  self.assertEqual(listing(self.data,self.station)['items'],[])

class ManualReviewTests(ManualRecordingsTests):
 def setup_review(self):
  sid='20261109T055133Z-704e15';folder=self.add(sid)
  manifest=json.loads((folder/'manifest.json').read_text());# Manual sessions may have no spool_generation field.
  manifest.pop('spool_generation',None)
  (folder/'manifest.json').write_text(json.dumps(manifest))
  (folder/'buffer-state.json').write_text(json.dumps({'segments':[{'start':100,'end':101}]}))
  # Production's notifications and sessions share the external data root.
  (self.root/'sessions').symlink_to(self.station/'sessions',target_is_directory=True)
  return sid,folder
 def test_registration_is_suppressed_unclassified_and_idempotent(self):
  from manual_recordings import register_review
  sid,folder=self.setup_review();key=register_review(self.data,self.station,sid)
  workspace=self.root/'notifications/outbox'/key
  event=json.loads((workspace/'event.json').read_text())
  self.assertIsNone(event['classification']);self.assertIsNone(event['bounds'])
  self.assertEqual(json.loads((workspace/'delivery.json').read_text())['state'],'suppressed')
  self.assertEqual(register_review(self.data,self.station,sid),key)
  self.assertFalse((self.data/'email-reviews').exists())
 def test_selected_frame_crop_uses_native_recording(self):
  import av,numpy as np,shutil,io
  from unittest.mock import patch
  from PIL import Image
  from manual_recordings import register_review,prepare_review
  from email_review import save_review
  sid,folder=self.setup_review()
  with av.open(str(folder/'video.mp4'),'w') as output:
   stream=output.add_stream('libx264',rate=30);stream.width=64;stream.height=48;stream.pix_fmt='yuv420p'
   for i in range(3):
    pixels=np.zeros((48,64,3),dtype=np.uint8);pixels[:,:,i]=180
    frame=av.VideoFrame.from_ndarray(pixels,format='rgb24')
    for packet in stream.encode(frame):output.mux(packet)
   for packet in stream.encode():output.mux(packet)
  key=register_review(self.data,self.station,sid);workspace=self.root/'notifications/outbox'/key
  def preview(source,target,**kwargs):
   shutil.copyfile(source,target);return {'playback_frames_verified':True}
  with patch.dict('os.environ',{'XDG_RUNTIME_DIR':''}),patch('review_playback.build_preview',side_effect=preview):
   info=prepare_review(self.data,key,workspace,workspace)
   from review_playback import native_path
   self.assertEqual(native_path(self.data,key).resolve(),(folder/'video.mp4').resolve())
   self.assertFalse((workspace/'review.mp4').exists())
   seconds=info['timeline'][1]['time'];bounds=[5,6,20,18]
   with patch('review_archive.invalidate_event'),patch('email_review.finish_review'):
    saved=save_review(self.data,dict(id=key,label='anomalous',time=seconds,bounds=bounds))
   self.assertEqual(saved['review']['review_clip_time'],seconds)
   self.assertEqual(saved['review']['bounds'],bounds)
   with av.open(str(folder/'video.mp4')) as source:expected=list(source.decode(video=0))[1].to_image().crop((5,6,25,24))
   crop=self.data/'email-reviews/examples'/saved['review']['sample_id']/'native-object.png'
   with Image.open(crop) as actual:self.assertEqual(actual.tobytes(),expected.tobytes())

if __name__=='__main__':unittest.main()
