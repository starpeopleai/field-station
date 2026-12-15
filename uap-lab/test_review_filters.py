import unittest
from review_filters import matches,select,CLASSES,STATUSES
class FilterTests(unittest.TestCase):
 def setUp(self):self.rows=[dict(id=str(i),label=label,human_reviewed=reviewed) for i,(label,reviewed) in enumerate((('anomalous',False),('not_anomalous',False),('anomalous',True),('not_anomalous',True)))]
 def test_all_nine_combinations(self):
  for classification in CLASSES:
   for status in STATUSES:
    with self.subTest(classification=classification,status=status):
     rows,counts=select(self.rows,classification,status)
     expected=[r for r in self.rows if (classification=='all' or r['label']==classification) and (status=='all' or r['human_reviewed']==(status=='human_reviewed'))]
     self.assertEqual(rows,expected)
 def test_contextual_counts(self):
  rows,counts=select(self.rows,'anomalous','needs_review')
  self.assertEqual(counts,{'classification':{'all':2,'anomalous':1,'not_anomalous':1,'satellite':0},'review_status':{'all':2,'needs_review':1,'human_reviewed':1}})
 def test_satellite_overlap_order_and_contextual_counts(self):
  rows=[
   dict(label='anomalous',human_reviewed=False,satellite_prediction={'suggested':True}),
   dict(label='not_anomalous',human_reviewed=True,object_type='satellite'),
   dict(label='satellite',human_reviewed=True),
   dict(label='anomalous',human_reviewed=True,satellite_prediction={'suggested':True}),
   dict(label='satellite',human_reviewed=False,satellite_prediction=None),
   dict(label='not_anomalous',human_reviewed=False,satellite_prediction={'suggested':1}),
  ]
  classes=dict(all=set(range(6)),anomalous={0,3},not_anomalous={1,5},satellite={0,1,2})
  statuses=dict(all=set(range(6)),needs_review={0,4,5},human_reviewed={1,2,3})
  for classification,by_class in classes.items():
   for status,by_status in statuses.items():
    with self.subTest(classification=classification,status=status):
     selected,counts=select(iter(rows),classification,status)
     expected=[rows[i] for i in sorted(by_class & by_status)]
     self.assertEqual(selected,expected)
     self.assertEqual([r for r in rows if matches(r,classification,status)],expected)
     self.assertEqual(counts['classification'],{k:len(v & by_status) for k,v in classes.items()})
     self.assertEqual(counts['review_status'],{k:len(v & by_class) for k,v in statuses.items()})
 def test_bad_filters_rejected(self):
  for classification,status in [('unknown','all'),('all','unreviewed')]:
   with self.assertRaises(ValueError):select(self.rows,classification,status)
