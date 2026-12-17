import hashlib,json,tempfile,threading,tracemalloc,unittest
from pathlib import Path
from unittest.mock import patch
from rolling_buffer import RollingBuffer
class DurableTests(unittest.TestCase):
 def test_segment_hash_has_bounded_peak_and_includes_partial_tail(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{'CAPTURE_DURABLE_SPOOL':'1'}):
   root=Path(tmp);stop=threading.Event();stop.set()
   buffer=RollingBuffer(root,stop,root=root/'spool');run=buffer.new_run()
   block=bytes(range(256))*1024
   payloads=[block*12+b'final partial block',block,b'']
   names=[f'segment-{i:09d}.mkv' for i in range(len(payloads))]
   for name,data in zip(names,payloads):
    (run/name).write_bytes(data)
   (run/'segments.csv').write_text(''.join(f'{name},{i},{i+1}\n' for i,name in enumerate(names)))
   tracing=tracemalloc.is_tracing()
   if not tracing:tracemalloc.start()
   try:
    tracemalloc.reset_peak()
    before=tracemalloc.get_traced_memory()[0]
    buffer.ingest()
    peak=tracemalloc.get_traced_memory()[1]-before
   finally:
    if not tracing:tracemalloc.stop()
   entries=[json.loads(line) for line in (run/'segments-index.jsonl').read_text().splitlines()]
   self.assertEqual([entry['file'] for entry in entries],names)
   self.assertEqual(buffer.segments,entries)
   for i,(entry,data) in enumerate(zip(entries,payloads)):
    self.assertEqual((entry['start'],entry['end']),(i,i+1))
    self.assertEqual(entry['sha256'],hashlib.sha256(data).hexdigest())
    self.assertEqual(entry['bytes'],len(data))
    self.assertEqual(entry,json.loads((run/(names[i]+'.json')).read_text()))
   # Leave ample room for metadata without allocating even one old 1 MiB block.
   self.assertLess(peak,1024*1024)

 def test_failed_segment_sync_does_not_publish_or_advance_cursor(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{'CAPTURE_DURABLE_SPOOL':'1'}):
   root=Path(tmp);stop=threading.Event();stop.set()
   buffer=RollingBuffer(root,stop,root=root/'spool');run=buffer.new_run()
   name='segment-000000000.mkv'
   (run/name).write_bytes(b'original')
   (run/'segments.csv').write_text(f'{name},0,1\n')
   with patch('rolling_buffer.os.fsync',side_effect=OSError('sync failed')),patch('rolling_buffer.save') as save:
    with self.assertRaisesRegex(OSError,'sync failed'):buffer.ingest()
    save.assert_not_called()
   self.assertFalse((run/(name+'.json')).exists())
   self.assertFalse((run/'segments-index.jsonl').exists())
   self.assertEqual(buffer.segments,[])
   (run/name).write_bytes(b'retried')
   buffer.ingest()
   self.assertEqual(buffer.segments[0]['sha256'],hashlib.sha256(b'retried').hexdigest())

 def test_rotation_and_restart_never_delete_unacknowledged_evidence(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{'CAPTURE_DURABLE_SPOOL':'1'}):
   root=Path(tmp);stop=threading.Event();stop.set();buffer=RollingBuffer(root,stop,keep_seconds=1,root=root/'spool');run=buffer.new_run()
   for i in range(4):(run/f'segment-{i:09d}.mkv').write_bytes(b'evidence')
   (run/'segments.csv').write_text(''.join(f'segment-{i:09d}.mkv,{i},{i+1}\n' for i in range(4)));buffer.ingest()
   self.assertEqual(len(list(run.glob('*.mkv'))),4);self.assertEqual(len((run/'segments-index.jsonl').read_text().splitlines()),4)
   buffer.new_run();self.assertTrue((run/'segment-000000000.mkv').exists());self.assertTrue((run/'closed.json').exists())
 def test_append_list_ignores_partial_rows_and_never_reindexes_old_segments(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{'CAPTURE_DURABLE_SPOOL':'1'}):
   root=Path(tmp);stop=threading.Event();stop.set();buffer=RollingBuffer(root,stop,root=root/'spool');run=buffer.new_run()
   for i in range(2):(run/f'segment-{i:09d}.mkv').write_bytes(b'evidence')
   listing=run/'segments.csv';listing.write_text('segment-000000000.mkv,0,1\nsegment-000000001.mkv,1,');buffer.ingest();self.assertEqual(len(buffer.segments),1)
   with listing.open('a') as out:out.write('2\n')
   buffer.ingest();buffer.ingest();self.assertEqual(len((run/'segments-index.jsonl').read_text().splitlines()),2)
