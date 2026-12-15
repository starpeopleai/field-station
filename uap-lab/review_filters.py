"""Independent classification and human-review filters."""
CLASSES=('all','anomalous','not_anomalous','satellite')
STATUSES=('all','needs_review','human_reviewed')
def validate(classification,review_status):
 if classification not in CLASSES or review_status not in STATUSES:raise ValueError('Invalid review filters')
def matches(row,classification,review_status):
 class_match=classification=='all' or row['label']==classification
 if classification=='satellite':
  class_match=(row.get('object_type')=='satellite' or row['label']=='satellite') if row['human_reviewed'] else (row.get('satellite_prediction') or {}).get('suggested') is True
 return class_match and (review_status=='all' or bool(row['human_reviewed'])==(review_status=='human_reviewed'))

def select(rows,classification,review_status):
 validate(classification,review_status)
 class_counts=dict.fromkeys(CLASSES,0)
 status_counts=dict.fromkeys(STATUSES,0)
 selected=[]
 for row in rows:
  label=row['label']
  status='human_reviewed' if row['human_reviewed'] else 'needs_review'
  satellite=matches(row,'satellite','all')
  status_match=review_status=='all' or review_status==status
  class_match=satellite if classification=='satellite' else classification=='all' or classification==label

  # Each set of counts respects only the opposite filter. A satellite
  # can also count towards either binary label.
  if status_match:
   class_counts['all']+=1
   if label in ('anomalous','not_anomalous'):class_counts[label]+=1
   if satellite:class_counts['satellite']+=1
  if class_match:
   status_counts['all']+=1
   status_counts[status]+=1
   if status_match:selected.append(row)
 return selected,dict(classification=class_counts,review_status=status_counts)
