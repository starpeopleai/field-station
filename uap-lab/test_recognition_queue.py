import json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import lab
from recognition import journal_codec
from recognition_queue import local_summary
class LocalQueueTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.data=self.root/'lab';self.station=self.root/'station';self.sid='20261029T230000Z-abcdef';self.vid='a'*32
  (self.data/'recognition').mkdir(parents=True);(self.station/'sessions'/self.sid).mkdir(parents=True)
  self.patches=[patch.object(lab,'DATA',self.data),patch.object(lab,'STATION',self.station)];[p.start() for p in self.patches]
  self.meta={'id':self.vid,'provenance':{'session_id':self.sid}}
  lab.save(self.station/'sessions'/self.sid/'manifest.json',{'spool_generation':'run-a'})
  lab.save(self.station/'sessions'/self.sid/'buffer-state.json',{'segments':[{'start':1,'end':2}]})
  lab.save(self.data/'recognition/status.json',{'generation':'run-a','coverage_start_pts':1})
  with closing(sqlite3.connect(self.data/'recognition/results.sqlite')) as db, db:
   db.execute('CREATE TABLE frames(generation TEXT, sequence INTEGER, pts REAL, model TEXT, observations TEXT)')
   db.executemany('INSERT INTO frames VALUES(?,?,?,?,?)',[('run-a',i,1+i/60,'model-a',json.dumps([{'suggested_label':'unknown'}] if i==5 else [])) for i in range(61)])
  self.origin={'generation':'run-a','frames':[{'sequence':i} for i in range(60)]}
 def tearDown(self):
  [p.stop() for p in reversed(self.patches)];self.tmp.cleanup()
 def test_all_native_frames_reused_without_confirming_unknown(self):
  with patch('recognition_review.mapping',return_value=self.origin):r=local_summary(self.meta)
  self.assertEqual(r['state'],'review_required');self.assertEqual(r['processed_frames'],60);self.assertEqual(r['suggested_label_counts'],{'unknown':1});self.assertFalse(r['automatic_deletion']);self.assertFalse(r['human_confirmed'])
 def test_missing_frame_is_never_complete_or_negative(self):
  with closing(sqlite3.connect(self.data/'recognition/results.sqlite')) as db, db:db.execute('DELETE FROM frames WHERE sequence=30')
  with patch('recognition_review.mapping',return_value=self.origin):r=local_summary(self.meta)
  self.assertEqual(r['state'],'waiting_local_analysis');self.assertEqual(r['processed_frames'],59)
 def test_pending_checkpoint_does_not_run_mapping(self):
  with closing(sqlite3.connect(self.data/'recognition/results.sqlite')) as db, db:db.execute('DELETE FROM frames WHERE sequence>20')
  with patch('recognition_review.mapping') as mapping:r=local_summary(self.meta);mapping.assert_not_called()
  self.assertEqual(r['state'],'waiting_local_analysis')
 def test_partitioned_coverage_reads_each_database_once_and_sees_new_frames(self):
  folder=self.data/'recognition'
  (folder/'partitions').mkdir()
  with closing(sqlite3.connect(folder/'results.sqlite')) as db, db:
   db.execute('ATTACH DATABASE ? AS archive',(str(folder/'partitions/1.sqlite'),))
   db.execute('CREATE TABLE archive.frames AS SELECT * FROM frames WHERE sequence<=30')
   db.execute('DELETE FROM frames WHERE sequence<=30 OR sequence>56')
   db.execute("INSERT INTO frames VALUES('other',0,10,'model-a','[]')")
  with patch('recognition_review.mapping',return_value=self.origin) as mapping:
   with patch('recognition_history.sqlite3.connect',wraps=sqlite3.connect) as connect:
    self.assertEqual(local_summary(self.meta)['state'],'waiting_local_analysis')
    self.assertEqual(connect.call_count,2)
   mapping.assert_not_called()
   # Exactly 50 ms short qualifies for mapping. All mapped frames must still exist.
   with closing(sqlite3.connect(folder/'results.sqlite')) as db, db:
    db.execute("INSERT INTO frames VALUES('run-a',57,1.95,'model-a','[]')")
   result=local_summary(self.meta)
   mapping.assert_called_once()
   self.assertEqual(result['state'],'waiting_local_analysis')
   self.assertEqual(result['processed_frames'],58)
   with closing(sqlite3.connect(folder/'results.sqlite')) as db, db:
    db.executemany("INSERT INTO frames VALUES('run-a',?,?,'model-a','[]')",[(i,1+i/60) for i in (58,59)])
   result=local_summary(self.meta)
   self.assertEqual(result['state'],'review_required')
   self.assertEqual(result['suggested_label_counts'],{'unknown':1})
 def test_precoverage_retains_reference_path(self):
  lab.save(self.data/'recognition/status.json',{'generation':'run-a','coverage_start_pts':3})
  with patch('recognition_review.mapping') as mapping:self.assertIsNone(local_summary(self.meta));mapping.assert_not_called()
 def test_ambiguous_mapping_is_not_accepted(self):
  with patch('recognition_review.mapping',side_effect=ValueError('ambiguous')):
   with self.assertRaisesRegex(ValueError,'ambiguous'):local_summary(self.meta)

 def test_mixed_compressed_and_legacy_observations(self):
  from recognition.journal_codec import encode_observations
  rows=[{'suggested_label':'anomalous'}]*100
  with closing(sqlite3.connect(self.data/'recognition/results.sqlite')) as db,db:
   db.execute('UPDATE frames SET observations=? WHERE sequence=6',(encode_observations(json.dumps(rows)),))
  with patch('recognition_review.mapping',return_value=self.origin):r=local_summary(self.meta)
  self.assertEqual(r['processed_frames'],60);self.assertEqual(r['suggested_label_counts'],{'unknown':1,'anomalous':100})

 @unittest.skipIf(journal_codec.orjson is None,'optional orjson unavailable')
 def test_label_summary_uses_fast_parser_for_compressed_and_text_frames(self):
  rows=[dict(suggested_label=label,shape_descriptor=[.125]*64)
        for label in ('not_anomalous','anomalous','not_anomalous')]
  payload=journal_codec.encode_observations(json.dumps(rows))
  self.assertIsInstance(payload,bytes)
  with closing(sqlite3.connect(self.data/'recognition/results.sqlite')) as db,db:
   db.execute('UPDATE frames SET observations=? WHERE sequence=6',(payload,))
  with patch('recognition_review.mapping',return_value=self.origin),patch.object(journal_codec,'json',wraps=json) as parser:
   result=local_summary(self.meta)
   parser.loads.assert_not_called()
  self.assertEqual(list(result['suggested_label_counts'].items()),[('unknown',1),('not_anomalous',2),('anomalous',1)])
  self.assertEqual(result['suggested_objects'],4)
  self.assertEqual((result['recognition_first_sequence'],result['recognition_last_sequence']),(0,59))
