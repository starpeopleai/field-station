import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from detection_library import listing

class DetectionCountsTests(unittest.TestCase):
 def test_overlapping_views_count_all_visible_rows_before_pagination(self):
  with tempfile.TemporaryDirectory() as tmp:
   data=Path(tmp)/'lab';data.mkdir()
   keys=[f'video:{i:032x}:{i:032x}' for i in range(7)]
   rows=[dict(id=keys[i],kind='video',created=100,captured_epoch=stamp,label=label,human_reviewed=reviewed)
         for i,(stamp,label,reviewed) in enumerate([
          (9.99,'anomalous',False),(10,'anomalous',False),(10,'not_anomalous',False),
          (10.25,'anomalous',True),(10.5,'not_anomalous',True),(10.99,'satellite',True),
          (11,'anomalous',True)])]
   (data/'starred-objects.json').write_text(json.dumps(dict(objects={keys[i]:{} for i in (1,2,4,6)})))
   (data/'review-pins.json').write_text(json.dumps({keys[1]:200}))
   expected=dict(all=[1,5,4,3,2],starred=[1,4,2],anomalous=[1,3],not_anomalous=[4,2],
                 needs_review=[1],human_reviewed=[5,4,3],human_reviewed_anomalous=[3])
   counts={view:len(indices) for view,indices in expected.items()}
   with patch.dict('os.environ',CAPTURE_STATION_ROOT=tmp,XDG_RUNTIME_DIR=''), \
        patch('detection_library.refresh',return_value=((123,rows),False,None)):
    for view,indices in expected.items():
     with self.subTest(view=view):
      before=''
      for offset in range(0,len(indices),2):
       page=listing(data,view,before,2,captured_from=10,captured_to=10)
       self.assertEqual(page['counts'],counts)
       self.assertEqual(page['total'],len(indices))
       self.assertEqual([(r['id'],r['captured_epoch']) for r in page['items']],
                        [(keys[i],rows[i]['captured_epoch']) for i in indices[offset:offset+2]])
       before=page['next_cursor']
       self.assertEqual(bool(before),offset+2<len(indices))

 def test_manual_total_checks_current_manifests_without_loading_card_details(self):
  import manual_recordings
  with tempfile.TemporaryDirectory() as tmp:
   station=Path(tmp);data=station/'lab';sessions=station/'sessions'
   (data/'live').mkdir(parents=True)
   active,legacy,automatic,missing,linked=[f'20260101T120000Z-{i:06x}' for i in range(5)]
   records=[dict(session_id=sid,created=10) for sid in (active,legacy,automatic,missing,linked,active,'../invalid')]
   (data/'live/manual-sessions.json').write_text(json.dumps(records))
   for sid,manifest in [(active,dict(capture_origin='manual',state='recording')),
                        (legacy,dict(title='MANUAL session')), (automatic,dict(capture_origin='motion'))]:
    (sessions/sid).mkdir(parents=True)
    (sessions/sid/'manifest.json').write_text(json.dumps(manifest))
   (sessions/linked).symlink_to(sessions/active,target_is_directory=True)
   self.assertEqual(manual_recordings.listing(data,station,limit=1)['total'],2)

   with patch.dict('os.environ',CAPTURE_STATION_ROOT=tmp,XDG_RUNTIME_DIR=''), \
        patch('detection_library.refresh',return_value=((123,[]),False,None)), \
        patch.object(manual_recordings,'read',wraps=manual_recordings.read) as read:
    # The detection time filter does not constrain the manual source total.
    page=listing(data,captured_from=20)
    self.assertEqual(page['source_counts']['manual_recordings'],2)
    self.assertCountEqual([call.args[0] for call in read.call_args_list],
                          [data/'live/manual-sessions.json']+[sessions/sid/'manifest.json' for sid in (active,legacy,automatic,missing)])
    manifest=sessions/active/'manifest.json'
    manifest.unlink()
    self.assertEqual(listing(data)['source_counts']['manual_recordings'],1)
    manifest.write_text('{"capture_origin":"manual"}')
    self.assertEqual(listing(data)['source_counts']['manual_recordings'],2)

 def test_ready_arrivals_do_not_mark_partial_library_counts_complete(self):
  with tempfile.TemporaryDirectory() as tmp:
   data=Path(tmp)/'uap-lab';data.mkdir()
   with patch('detection_library.refresh',return_value=(None,True,None)),patch('recognition.recognition_alerts.recent_detections',return_value=([],True)):
    result=listing(data,view='needs_review')
   self.assertTrue(result['ready']);self.assertFalse(result['indexing']);self.assertTrue(result['counts_indexing'])

 def test_complete_cached_counts_remain_available_during_refresh(self):
  for stamp in (-1,123):
   with self.subTest(stamp=stamp),tempfile.TemporaryDirectory() as tmp:
    data=Path(tmp)/'uap-lab';data.mkdir()
    with patch('detection_library.refresh',return_value=((stamp,[]),True,None)),patch('recognition.recognition_alerts.recent_detections',return_value=([],True)):
     result=listing(data,view='needs_review')
    self.assertFalse(result['counts_indexing'])

 def test_partial_cached_counts_are_not_ready(self):
  with tempfile.TemporaryDirectory() as tmp:
   data=Path(tmp)/'uap-lab';data.mkdir()
   with patch('detection_library.refresh',return_value=((0,[]),True,None)),patch('recognition.recognition_alerts.recent_detections',return_value=([],True)):
    result=listing(data,view='needs_review')
   self.assertTrue(result['counts_indexing'])

 def test_complete_arrivals_avoid_archived_event_scan(self):
  from detection_library import collect
  with tempfile.TemporaryDirectory() as tmp:
   data=Path(tmp)/'uap-lab';data.mkdir()
   row=dict(id='a'*32,kind='detection',created=123,label='anomalous',human_reviewed=False,model_label='anomalous')
   with patch('recognition.recognition_alerts.recent_detections',return_value=([row],True)),patch('queue_index.ordered',side_effect=AssertionError('Archived events must not be scanned')),patch('labeled_frames.listing',return_value={'items':[]}):
    self.assertEqual(collect(data),[row])
