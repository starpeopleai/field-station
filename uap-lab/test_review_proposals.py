import json,sqlite3,sys,tempfile,unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import recognition_review
from recognition.journal_codec import encode_observations
class Suggestions(unittest.TestCase):
 def test_count_off_page_frames_and_keep_partial_frames_in_order(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   (root/'recognition').mkdir()
   meta=dict(sha256='a'*64,width=1920,height=1080)
   lab=SimpleNamespace(DATA=root,video_path=lambda _:root,
                       read=lambda path,default=None: meta if path.name=='video.json' else default)
   frames=[dict(sequence=i,time=i*1001/60000) for i in range(5)]
   def batch(start,count):
    return json.dumps([dict(box=[i,2,3,4],proposed_track_id=str(i),suggested_label='bird',
                            scores={'bird':.91},ambiguous_link=False,direction_change_degrees=None,
                            shape_descriptor=[.125]*64) for i in range(start,start+count)])
   payloads=[encode_observations(batch(0,3)),'[]',encode_observations(batch(3,3)),
             batch(6,2),encode_observations(batch(8,4))]
   with closing(sqlite3.connect(root/'recognition/results.sqlite')) as db,db:
    db.execute('CREATE TABLE frames(generation TEXT,sequence INTEGER,observations TEXT)')
    db.executemany("INSERT INTO frames VALUES('run',?,?)",enumerate(payloads))
   with patch.dict(sys.modules,lab=lab),patch.object(recognition_review,'mapping',return_value=dict(generation='run',frames=frames)):
    full=recognition_review.proposals('video')
    with patch.object(recognition_review,'decode_observations',wraps=recognition_review.decode_observations) as decode:
     page=recognition_review.proposals('video',after=3,limit=3)
    self.assertEqual(page,dict(full,items=full['items'][4:7],next_after=6))
    self.assertEqual([(r['index'],r['sequence'],r['time']) for r in page['items']],
                     [(4,2,frames[2]['time']),(5,2,frames[2]['time']),(6,3,frames[3]['time'])])
    self.assertEqual((page['analyzed_frames'],page['total_suggestions']),(5,12))
    self.assertEqual([call.args[0] for call in decode.call_args_list],payloads[2:4])
    end=recognition_review.proposals('video',after=11)
    self.assertEqual((end['items'],end['next_after'],end['total_suggestions']),([],None,12))

 def test_pagination_and_sha_review_protection(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);folder=root/'video';folder.mkdir();(root/'recognition').mkdir();meta=dict(sha256='a'*64,width=1920,height=1080);records={str(folder/'video.json'):meta};fake=SimpleNamespace(DATA=root,video_path=lambda _:folder,read=lambda path,default=None: records.get(str(path),default))
   c=sqlite3.connect(root/'recognition/results.sqlite');c.execute('CREATE TABLE frames(generation TEXT,sequence INTEGER,observations TEXT)');objects=[dict(box=[1,2,3,4],proposed_track_id=str(i),suggested_label='bird',scores={'bird':.9},ambiguous_link=False,direction_change_degrees=None) for i in range(105)];c.execute('INSERT INTO frames VALUES(?,?,?)',('run',1,json.dumps(objects)));c.commit();c.close()
   with patch.dict(sys.modules,lab=fake),patch.object(recognition_review,'mapping',return_value=dict(generation='run',frames=[dict(sequence=1,time=.1)])):
    first=recognition_review.proposals('video');second=recognition_review.proposals('video',after=first['next_after']);self.assertEqual(len(first['items']),100);self.assertEqual(len(second['items']),5);self.assertEqual(first['total_suggestions'],105);self.assertFalse(first['items'][0]['human_confirmed']);self.assertIsNone(second['next_after'])
    records[str(root/'reviewed-videos.json')]={'a'*64:{'completed':True}};self.assertEqual(recognition_review.proposals('video')['items'],[])
    records[str(root/'reviewed-videos.json')]={};records[str(root/'omitted-videos.json')]={'a'*64:{'excluded':True}};self.assertEqual(recognition_review.proposals('video')['items'],[])
