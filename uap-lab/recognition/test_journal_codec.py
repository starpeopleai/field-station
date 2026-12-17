import json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import journal_codec
from journal_codec import count_observations,encode_observations,decode_observations,suggested_labels
from recognition_store import RecognitionStore

class CodecTests(unittest.TestCase):
 def test_label_order_and_errors_match_full_decoding_with_or_without_orjson(self):
  rows=[dict(suggested_label=label,shape_descriptor=[.12345]*64,scores={'suggested_label':.9})
        for label in ('unknown','café','unknown','a"b')]
  raw=json.dumps(rows)
  for parser in (journal_codec.orjson,None):
   with patch.object(journal_codec,'orjson',parser):
    for value in ('[]',b'[ ]',raw,encode_observations(raw),'[{"suggested_label":"bird","score":NaN}]',
                  json.dumps([dict(suggested_label=2**80+1)])):
     self.assertEqual(suggested_labels(value),[row['suggested_label'] for row in decode_observations(value)])
    with self.assertRaises(KeyError):
     suggested_labels('[{"scores":{"suggested_label":0.9}}]')
    with self.assertRaises(json.JSONDecodeError):
     suggested_labels('[]x')

 @unittest.skipIf(journal_codec.orjson is None,'optional orjson unavailable')
 def test_off_page_counts_avoid_standard_json_for_compressed_frames(self):
  payload=encode_observations(json.dumps([dict(shape_descriptor=[.125]*64)]*5))
  self.assertIsInstance(payload,bytes)
  with patch.object(json,'loads',side_effect=AssertionError('Used standard JSON decoder')):
   self.assertEqual(count_observations(payload),5)

 def test_counts_match_decoding_with_legacy_json_and_without_orjson(self):
  raw=json.dumps([dict(box=[1,2,3,4],note='nested ],[',scores={'bird':.9})]*40)
  for parser in (journal_codec.orjson,None):
   with patch.object(journal_codec,'orjson',parser):
    for value in ('[]',b'[ ]',raw,encode_observations(raw),'[{"score":NaN}]'):
     self.assertEqual(count_observations(value),len(decode_observations(value)))
    with self.assertRaises(json.JSONDecodeError):
     count_observations('[{}]x')

 def test_empty_frame_returns_a_fresh_list_without_parsing_json(self):
  with patch.object(json,'loads',side_effect=AssertionError('Parsed empty frame')):
   first=decode_observations('[]')
   first.append({'box':[1,2,3,4]})
   self.assertEqual(decode_observations('[]'),[])

 def test_only_exact_empty_array_text_takes_shortcut(self):
  for raw in ('[ ]',b'[]','{}','[0]','[{"box":[1,2,3,4]}]'):
   self.assertEqual(decode_observations(raw),json.loads(raw))
  for raw in ('','[','[]x',b'[]x'):
   with self.assertRaises(json.JSONDecodeError):decode_observations(raw)

 def test_lossless_and_legacy(self):
  rows=[dict(box=[1.2,3.4,5,6],shape_descriptor=[.12345]*64,suggested_label='anomalous',proposed_track_id=str(i)) for i in range(2500)]
  raw=json.dumps(rows);encoded=encode_observations(raw)
  self.assertIsInstance(encoded,bytes);self.assertLess(len(encoded),len(raw)/4)
  self.assertEqual(decode_observations(encoded),rows);self.assertEqual(decode_observations(raw),rows)
  self.assertEqual(encode_observations('[]'),'[]')
 def test_rollover_keeps_compressed_payload(self):
  with tempfile.TemporaryDirectory() as d:
   store=RecognitionStore(Path(d)/'results.sqlite');store.partition_bytes=1
   rows=[dict(box=[1,2,3,4],suggested_label='anomalous')]*100
   store.add('run',dict(sequence=1,pts_seconds=1,received_epoch=1,observations=rows),'model');store.commit(dict(last_sequence=1),None);store.close()
   db=sqlite3.connect(next((Path(d)/'partitions').glob('*.sqlite')))
   try:self.assertEqual(decode_observations(db.execute('SELECT observations FROM frames').fetchone()[0]),rows)
   finally:db.close()
