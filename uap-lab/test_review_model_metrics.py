import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime
from observation_metrics import TZ,response
from review_model_metrics import commit_review,snapshot
class ReviewMetricsTests(unittest.TestCase):
 def record(self,id,label='not_anomalous',version='old',reviewed=10):
  return dict(event_id=id,sample_id=id,reviewed_epoch=reviewed,human_confirmed=True,label=label,pre_review_models=dict(captured_epoch=datetime(2026,11,17,12,tzinfo=TZ).timestamp(),predictions={'human':dict(version=version,settings_revision=0,label='anomalous')}))
 def test_history_survives_model_switch_without_misattribution(self):
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);commit_review(data,self.record('one'));commit_review(data,self.record('two','anomalous','new'))
   with patch('review_model_metrics.state',return_value={'models':[dict(lane='human',version='new',available=True,settings_revision=0)]}):d=snapshot(data,datetime(2026,11,18,12,tzinfo=TZ).timestamp())
   history=next(r for r in d['timelines'] if r['lane']=='human')['periods']['7']['daytime']
   self.assertEqual((history['fp'],history['tp']),(1,1));self.assertEqual({r['version'] for r in history['points'][0]['models']},{'old','new'})
   active=next(r for r in d['series'] if r['active']);self.assertEqual(active['periods']['7']['daytime']['fp'],0)
 def test_correction_updates_counts_and_deletion_removes_it(self):
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);commit_review(data,self.record('one'));commit_review(data,self.record('one','anomalous',reviewed=11))
   with patch('review_model_metrics.state',return_value={'models':[]}):
    d=snapshot(data,datetime(2026,11,18,12,tzinfo=TZ).timestamp());self.assertEqual(d['series'][0]['summaries']['0']['tp'],1);self.assertEqual(d['series'][0]['summaries']['0']['fp'],0)
    record=self.record('one',reviewed=12);record['deleted']=True;commit_review(data,record);self.assertFalse(snapshot(data)['series'])
 def test_capture_cutoffs_are_inclusive_and_split_same_day_reviews(self):
  with tempfile.TemporaryDirectory() as t,patch('review_model_metrics.state',return_value={'models':[]}):
   data=Path(t);now=datetime(2026,11,18,12,tzinfo=TZ).timestamp()+.5
   for days in (0,1,7,30):
    cutoff=now-days*86400
    for offset in (0,.25 if not days else -.25):
     record=self.record(f'{days}-{offset}',reviewed=now+10)
     record['pre_review_models']['captured_epoch']=cutoff+offset
     commit_review(data,record)
   result=snapshot(data,now)
   self.assertEqual(result['updated_epoch'],now)
   self.assertEqual(result['missing_predictions'],8)
   periods=result['series'][0]['periods']
   self.assertEqual([periods[k]['daytime']['fp'] for k in ('1','7','30','0')],[2,4,6,7])
   self.assertEqual([p['fp'] for p in periods['30']['daytime']['points']],[1,2,2,1])
   self.assertEqual(snapshot(data,now+.125)['series'][0]['summaries']['1']['fp'],1)

 def test_active_then_first_matching_window_and_revision_order(self):
  models=[dict(lane='human',version='current',available=True)]
  with tempfile.TemporaryDirectory() as t,patch('review_model_metrics.state',return_value={'models':models}):
   data=Path(t);now=datetime(2026,11,18,12,tzinfo=TZ).timestamp()
   for i,(version,revision,age) in enumerate([('a',0,8),('z',10,0),('z',2,0),(None,0,0),('b',1,3)]):
    record=self.record(str(i),version=version)
    frozen=record['pre_review_models'];frozen['captured_epoch']=now-age*86400
    frozen['predictions']['human']['settings_revision']=revision
    commit_review(data,record)
   result=snapshot(data,now);series=result['series']
   self.assertEqual([(m['version'],m['settings_revision']) for m in series],
                    [('current',0),(None,0),('z',2),('z',10),('b',1),('a',0)])
   self.assertEqual(list(series[-1]['periods']),['30','0'])
   human=next(t for t in result['timelines'] if t['lane']=='human')
   point=human['periods']['1']['daytime']['points'][0]
   self.assertEqual([m['revision'] for m in point['models']],[0,2,10])

 def test_endpoint_includes_prediction_history_and_activation(self):
  with tempfile.TemporaryDirectory() as t,patch('observation_metrics.snapshot',return_value={'ready':True}),patch('review_model_metrics.snapshot',return_value={'timelines':['history']}),patch('model_activation.status',return_value={'ready':True}):
   d=response(Path(t));self.assertEqual(d['reviewed_models']['timelines'],['history']);self.assertTrue(d['model_activation']['ready'])
