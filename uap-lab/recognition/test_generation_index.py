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
