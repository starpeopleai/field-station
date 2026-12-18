import hashlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from recognition_service import read_index,verify_source
class GenerationIndexTests(unittest.TestCase):
 def test_new_generation_waits_for_first_segment(self):
  with tempfile.TemporaryDirectory() as tmp:self.assertEqual(read_index(Path(tmp),0),(b'',0,b''))
 def test_missing_existing_index_fails_closed(self):
  with tempfile.TemporaryDirectory() as tmp:
   with self.assertRaises(FileNotFoundError):read_index(Path(tmp),100)
 def test_partial_append_is_not_claimed_complete(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'segments-index.jsonl').write_bytes(b'{"file":"a"}\n{"file":')
   line,offset,nextline=read_index(root,0);self.assertTrue(line.endswith(b'\n'));self.assertFalse(nextline.endswith(b'\n'));self.assertEqual(offset,len(line))

class SourceVerificationTests(unittest.TestCase):
 def test_streams_complete_segment_including_final_partial_block(self):
  with tempfile.TemporaryDirectory() as tmp:
   source=Path(tmp)/'segment.mkv'
   data=bytes(range(256))*4096+b'tail'
   expected=hashlib.sha256(data).hexdigest()
   source.write_bytes(data)
   with patch.object(Path,'read_bytes',side_effect=AssertionError('Whole segment read')):
    self.assertIs(verify_source(source,expected),True)
   source.write_bytes(data[:-1]+b'!')
   with self.assertRaisesRegex(ValueError,'Native segment checksum mismatch'):
    verify_source(source,expected)

 def test_missing_and_empty_segments_are_distinct(self):
  with tempfile.TemporaryDirectory() as tmp:
   source=Path(tmp)/'segment.mkv'
   empty=hashlib.sha256(b'').hexdigest()
   with self.assertRaises(FileNotFoundError):verify_source(source,empty)
   source.touch()
   self.assertIs(verify_source(source,empty),True)
   with self.assertRaises(ValueError):verify_source(source,hashlib.sha256(b'x').hexdigest())

class InitialSegmentTests(unittest.TestCase):
 def test_first_checkpoint_stops_at_the_first_complete_entry(self):
  from contextlib import nullcontext
  from io import BytesIO
  import recognition_service
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);folder=root/'run-a';folder.mkdir()
   (root/'active.json').write_text('{"generation":"run-a"}')
   (root/'policy.json').write_text('{"version":"test"}')
   first=b'{"start":1.25}\n'
   index=BytesIO(first+b'{"start":2.25}\n')
   original_open=Path.open
   def open_file(path,*args,**kwargs):
    if path==folder/'segments-index.jsonl':return nullcontext(index)
    return original_open(path,*args,**kwargs)
   config=dict(spool=root,policy=root/'policy.json')
   with patch.object(recognition_service,'RecognitionStore') as store, \
        patch.object(Path,'open',open_file):
    writer=store.return_value
    writer.load.return_value=(None,None)
    writer.commit.side_effect=StopIteration
    with self.assertRaises(StopIteration):
     recognition_service.run(config,root/'output',None)
    self.assertEqual(index.tell(),len(first))
    state,background=writer.commit.call_args.args
    self.assertEqual((state['generation'],state['offset'],state['coverage_start_pts']),('run-a',0,1.25))
    self.assertIsNone(background)

 def test_start_offset_reopens_the_selected_record(self):
  from recognition_service import initial_segment
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   first='{"start":0,"note":"café"}\r\n'.encode()
   second=b'{"start":1.001}\n'
   (root/'segments-index.jsonl').write_bytes(first+second+b'{"start":2.002}')
   for choice in (None,0,-2,1,-1):
    with self.subTest(choice=choice):
     entry,offset=initial_segment(root,choice)
     if choice in (None,0,-2):
      self.assertEqual((entry['start'],offset),(0,0))
      self.assertEqual(read_index(root,offset)[0],first)
     else:
      self.assertEqual((entry['start'],offset),(1.001,len(first)))
      self.assertEqual(read_index(root,offset)[0],second)

 def test_incomplete_tail_stays_unavailable_until_newline(self):
  from recognition_service import initial_segment
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);index=root/'segments-index.jsonl'
   with self.assertRaises(FileNotFoundError):initial_segment(root,None)
   for contents in (b'',b'{"start":0}'):
    index.write_bytes(contents)
    with self.assertRaisesRegex(ValueError,'Requested initial segment unavailable'):
     initial_segment(root,None)
   with index.open('ab') as out:out.write(b'\n{"start":1}')
   with self.assertRaises(ValueError):initial_segment(root,1)
   with self.assertRaises(IndexError):initial_segment(root,-2)
   with index.open('ab') as out:out.write(b'\n')
   self.assertEqual(initial_segment(root,1),({'start':1},len(b'{"start":0}\n')))
