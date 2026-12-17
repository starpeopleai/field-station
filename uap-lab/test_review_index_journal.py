import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from email_training import review_batch,current_review_index
class JournalTests(unittest.TestCase):
 def test_recovery_reuses_manifest_rows_and_strips_only_model_snapshots(self):
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);root=data/'email-reviews';pending=root/'pending-index'
   pending.mkdir(parents=True);(pending/'enabled').touch()
   first=dict(event_id='a'*32,label='anomalous',reviewed_epoch=1.25,multiclass_ready=True)
   second=dict(first,event_id='b'*32,label='not_anomalous',deleted=True,reviewed_epoch=2.5)
   manifest=root/'training-manifest.json'
   manifest.write_text(json.dumps(dict(examples=[first,dict(second,deleted=False,reviewed_epoch=2)])))
   sample=root/'examples'/second['event_id'];sample.mkdir(parents=True)
   recovered=dict(second,pre_review_models={})
   (sample/'review.json').write_text(json.dumps(recovered))
   (pending/(sample.name+'.json')).touch()
   with patch('email_training.json.dumps',wraps=json.dumps) as encode,patch('time.time',return_value=3.75):
    with review_batch(data):
     rows=current_review_index(data)
   self.assertEqual(json.loads(manifest.read_text()),dict(updated_epoch=3.75,examples=[first,second],classes=['anomalous']))
   self.assertEqual(rows,[first,recovered])
   # The serializer should receive the existing clean row, even during recovery.
   self.assertIs(encode.call_args.args[0]['examples'][0],rows[0])

 def test_batch_corrections_keep_manifest_order_and_current_event_revision(self):
  from email_review import annotation_revision,event_reviews
  from email_training import store_review
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);root=data/'email-reviews';event='a'*32;sample='b'*32;other='c'*32
   legacy=dict(event_id=event,label='anomalous',reviewed_epoch=1,human_confirmed=True)
   untouched=dict(legacy,event_id=other)
   for row in (legacy,untouched):
    target=root/'examples'/row['event_id'];target.mkdir(parents=True)
    (target/'review.json').write_text(json.dumps(row))
   manifest=root/'training-manifest.json'
   manifest.write_text(json.dumps(dict(examples=[legacy,untouched])))
   def save(key,stamp,label,**fields):
    record=dict(legacy,sample_id=key,reviewed_epoch=stamp,label=label,source='test',
                message_id=str(stamp),multiclass_ready=True,**fields)
    return store_review(data,record,b'crop')
   with review_batch(data):
    self.assertEqual(event_reviews(data,event),[legacy])
    save(event,2,'not_anomalous')
    save(sample,3,'anomalous')
    before=annotation_revision(data,event)
    self.assertEqual(event_reviews(data,other),[untouched])
    save(event,4,'anomalous')
    self.assertNotEqual(annotation_revision(data,event),before)
    save(sample,5,'not_anomalous',deleted=True)
    save(event,1,'not_anomalous')  # Older message must reread the current record.
    self.assertEqual(save(sample,5,'not_anomalous',deleted=True),'already_imported')
    rows=current_review_index(data)
    self.assertEqual([r['reviewed_epoch'] for r in rows],[1,5,4])
    self.assertEqual(rows[0],untouched)
    self.assertTrue(rows[1]['deleted'])
    self.assertEqual(rows[2]['label'],'anomalous')
    self.assertEqual(current_review_index(data,event),rows[1:])
    self.assertCountEqual(event_reviews(data,event),rows[1:])
    revision=annotation_revision(data,event)
   self.assertIsNone(current_review_index(data))
   published=json.loads(manifest.read_text())
   self.assertEqual(published['classes'],['anomalous'])
   self.assertEqual(published['examples'],[{k:v for k,v in r.items() if k!='pre_review_models'} for r in rows])
   self.assertEqual(annotation_revision(data,event),revision)

 def test_interrupted_save_replays_only_pending_records(self):
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);root=data/'email-reviews';pending=root/'pending-index';pending.mkdir(parents=True);(pending/'enabled').write_text('1')
   key='a'*32;other='b'*32
   rows=[dict(event_id=key,label='anomalous'),dict(event_id=other,label='anomalous')]
   (root/'training-manifest.json').write_text(json.dumps(dict(examples=rows)))
   path=root/'examples'/key;path.mkdir(parents=True);(path/'review.json').write_text(json.dumps(dict(event_id=key,label='not_anomalous')));(pending/(key+'.json')).write_text('{}')
   with patch('email_training.replay_review_receipts',side_effect=AssertionError('Historical scan')),patch('concurrent.futures.ThreadPoolExecutor',side_effect=AssertionError('Full rebuild')):
    with review_batch(data):
     updated={r['event_id']:r for r in current_review_index(data)};self.assertEqual(updated[key]['label'],'not_anomalous');self.assertEqual(updated[other]['label'],'anomalous')
   self.assertFalse(list(pending.glob('*.json')));self.assertTrue((pending/'enabled').exists());self.assertEqual(len(json.loads((root/'training-manifest.json').read_text())['examples']),2)
 def test_missing_uncommitted_record_does_not_remove_existing_label(self):
  with tempfile.TemporaryDirectory() as t:
   data=Path(t);root=data/'email-reviews';pending=root/'pending-index';pending.mkdir(parents=True);(pending/'enabled').write_text('1');key='a'*32
   (root/'training-manifest.json').write_text(json.dumps(dict(examples=[dict(event_id=key,label='anomalous')])));(pending/(key+'.json')).write_text('{}')
   with review_batch(data):self.assertEqual(current_review_index(data)[0]['label'],'anomalous')
