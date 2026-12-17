import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
from temporal_model import FEATURES, fit, shape_descriptor
from temporal_runtime import TemporalRuntime, add_shape_descriptors
from native_tracks import NativeTracks

class ShapeDescriptorTests(unittest.TestCase):
    def test_exact_training_descriptors_in_observation_order(self):
        rng = np.random.default_rng(42)
        image = rng.integers(256, size=(108, 192), dtype=np.uint8)
        image[:8, :8] = 255
        boxes = [[0, 0, 8, 8], [189, 105, 3, 3], [0, 0, 192, 108], [1, 2, 13, 9]]
        boxes.extend(rng.integers([0, 0, 3, 3], [160, 76, 33, 33], size=(255, 4)).tolist())
        for count in (0, 1, 2, 3, 127, 128, 129, len(boxes)):
            with self.subTest(count=count):
                observations = [dict(box=box, proposed_track_id=i, sequence=7, pts_seconds=7/60)
                                for i, box in enumerate(boxes[:count])]
                expected = []
                for obs in observations:
                    x, y, w, h = obs['box']
                    expected.append(dict(obs, shape_descriptor=shape_descriptor(image[y:y+h, x:x+w])))
                add_shape_descriptors(image, observations)
                self.assertEqual(observations, expected)

    def test_other_input_formats_keep_scalar_conversion(self):
        rng = np.random.default_rng(43)
        for image in (rng.integers(256, size=(16, 16, 3), dtype=np.uint8),
                      rng.random((16, 16), dtype=np.float32)):
            observations = [dict(box=[0, 0, 16, 16]) for _ in range(3)]
            add_shape_descriptors(image, observations)
            self.assertEqual([obs['shape_descriptor'] for obs in observations], [shape_descriptor(image)] * 3)

class TemporalRuntimeTests(unittest.TestCase):
 def test_search_reuses_one_work_array_and_preserves_every_distance(self):
  rng=np.random.default_rng(731)
  runtime=TemporalRuntime('synthetic')
  runtime.scale=np.linspace(.1,2,len(FEATURES))
  runtime.bank=rng.normal(size=(513,len(FEATURES)))
  runtime.bank.flags.writeable=False
  runtime.labels=['bird']*len(runtime.bank)
  tracks={i:{} for i in range(7)}
  def observations(frame):
   return [dict(proposed_track_id=i,box=[10*i+frame*i,10,8,8],
                shape_descriptor=rng.random(64).tolist()) for i in reversed(tracks)]
  runtime.observe_many(observations(0),tracks,0.,1000,500)
  runtime.observe_many(observations(1),tracks,.017,1000,500)
  rows=observations(2)
  vectors=[runtime.vector(row,tracks[row['proposed_track_id']].copy(),.051,1000,500) for row in rows]
  expected=np.mean((runtime.bank[None,:,:]-np.asarray(vectors)[:,None,:])**2,axis=2)
  with patch('temporal_runtime.np.subtract',wraps=np.subtract) as subtract, \
       patch('temporal_runtime.np.square',wraps=np.square) as square, \
       patch.object(runtime,'result',wraps=runtime.result) as result:
   runtime.observe_many(rows,tracks,.051,1000,500)
  np.testing.assert_array_equal([call.args[1] for call in result.call_args_list],expected)
  subtract.assert_called_once()
  square.assert_called_once()
  work=subtract.call_args.args[1]
  self.assertEqual(work.shape,(len(rows),len(runtime.bank),len(FEATURES)))
  self.assertIs(subtract.call_args.kwargs['out'],work)
  self.assertIs(square.call_args.kwargs['out'],work)

 def test_bounded_batches_match_individual_predictions_and_history(self):
  runtime=TemporalRuntime('synthetic')
  runtime.scale=np.ones(len(FEATURES))
  runtime.bank=np.zeros((2048,len(FEATURES)))
  # Identical distances must pick the first label, including its motion check.
  runtime.labels=['satellite']+['bird']*2047
  tracks={i:{} for i in range(35)}
  reference={i:{} for i in tracks}
  for frame,pts in enumerate((0.,.017,.050,.067)):
   rows=[dict(proposed_track_id=i,box=[10*i+frame*(i%4),10,8,8],
              shape_descriptor=[frame/10]*64) for i in reversed(tracks)]
   expected=[]
   for row in rows:
    result=runtime.observe(row,reference[row['proposed_track_id']],pts,1000,500)
    expected.append(dict(row,temporal=result) if result is not None else row.copy())
   with patch('temporal_runtime.np.mean',wraps=np.mean) as mean:
    runtime.observe_many(rows,tracks,pts,1000,500)
   self.assertEqual(rows,expected)
   self.assertEqual(tracks,reference)
   sizes=[call.args[0].shape[:2] for call in mean.call_args_list]
   self.assertEqual(sizes,[(16,2048),(16,2048),(3,2048)] if frame>=2 else [])

 def test_bank_larger_than_pair_budget_still_searches_last_window(self):
  runtime=TemporalRuntime('synthetic')
  runtime.scale=np.ones(len(FEATURES))
  runtime.bank=np.ones((32769,len(FEATURES)))
  runtime.bank[-1]=0
  runtime.labels=['bird']*32768+['plane']
  tracks={0:{},1:{}}
  for frame in range(3):
   rows=[dict(proposed_track_id=i,box=[i,0,8,8],shape_descriptor=[0]*64) for i in tracks]
   runtime.observe_many(rows,tracks,frame/60,100,100)
  self.assertEqual([row['temporal']['nearest_label'] for row in rows],['plane','plane'])

 def test_turns_shape_and_restart_history_use_real_observations(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);path=root/'model.json';points=[dict(source_sha256='a',track_id='a',time=i/60,label='bird',bounds=dict(x=x,y=.2,w=.05,h=.05),shape_descriptor=[i/10]*64) for i,x in enumerate((.1,.11,.1))];path.write_text(json.dumps({'id':'model-one','temporal':fit(points)}))
   runtime=TemporalRuntime(path);runtime.refresh();tracker=NativeTracks('fixture')
   for i,p in enumerate(points):
    obs=tracker.update(i,p['time'],[[p['bounds']['x']*1000,200,50,50]])[0];obs['shape_descriptor']=p['shape_descriptor'];result=runtime.observe(obs,tracker.tracks[obs['proposed_track_id']],p['time'],1000,1000)
    if i==1:
     restored=NativeTracks('fixture');restored.tracks=json.loads(json.dumps(tracker.tracks));restored.serial=tracker.serial;restored.last_sequence=tracker.last_sequence;restored.last_pts=tracker.last_pts;tracker=restored
   self.assertEqual(result['nearest_label'],'bird');self.assertAlmostEqual(result['distance'],0);self.assertFalse(result['capture_control']);self.assertEqual(result['observations'],3)
 def test_no_model_or_no_confirmed_windows_never_invents_prediction(self):
  with tempfile.TemporaryDirectory() as tmp:
   runtime=TemporalRuntime(Path(tmp)/'missing.json');runtime.refresh();self.assertEqual(runtime.status()['state'],'unavailable')
   track={};obs={'box':[1,1,4,4],'shape_descriptor':[0]*64}
   for i in range(3):self.assertIsNone(runtime.observe(obs,track,i/60,100,100))
 def test_invalid_model_cannot_remain_active(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'model.json';path.write_text(json.dumps({'id':'bad','temporal':{'state':'trained','feature_names':[]}}));runtime=TemporalRuntime(path);runtime.refresh();self.assertIsNone(runtime.bank);self.assertIn('schema',runtime.error)

 def test_retired_examples_are_preserved_but_not_loaded(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'model.json'
   model={'id':'historic','temporal':{'state':'trained','feature_names':FEATURES,'scale':[1]*len(FEATURES),'samples':[{'label':label,'features':[0]*len(FEATURES)} for label in ('house','antenna','telephone_pole','bird')]}}
   path.write_text(json.dumps(model));original=path.read_bytes()
   runtime=TemporalRuntime(path);runtime.refresh()
   self.assertEqual(runtime.labels,['bird']);self.assertEqual(path.read_bytes(),original)
   model['temporal']['samples'].pop();path.write_text(json.dumps(model));runtime.refresh()
   self.assertIsNone(runtime.bank);self.assertEqual(runtime.state,'needs_temporal_annotations')
