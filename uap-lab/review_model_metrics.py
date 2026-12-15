"""Prospective, immutable model predictions compared with durable human reviews.

No inference or training occurs in the review-save path. Missing pre-review
predictions remain missing, rather than being reconstructed after seeing labels.
"""
import copy,json,math,sqlite3,time
from contextlib import closing,contextmanager
from pathlib import Path
from datetime import datetime
from object_model_scores import connect
from model_settings import LANES,state


def initialize(db):
 db.execute('CREATE TABLE IF NOT EXISTS reviewed_predictions (id TEXT, lane TEXT, version TEXT, revision INTEGER, captured REAL, day TEXT, light TEXT, reviewed REAL, prediction TEXT, label TEXT, deleted INTEGER, PRIMARY KEY(id,lane))')
 db.execute('CREATE TABLE IF NOT EXISTS reviewed_prediction_records (id TEXT PRIMARY KEY, reviewed REAL, payload TEXT)')
 db.execute('CREATE INDEX IF NOT EXISTS reviewed_prediction_period ON reviewed_predictions(captured)')
 db.execute('CREATE INDEX IF NOT EXISTS reviewed_prediction_missing ON reviewed_predictions(id) WHERE deleted=0 AND prediction IS NULL')

@contextmanager
def read_predictions(data):
 path=Path(data)/'model-inspector/object-scores.sqlite'
 if path.is_file():
  with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
   if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='reviewed_predictions'").fetchone():
    yield db
    return
 with connect(data,timeout=2) as db:
  initialize(db)
  yield db


def freeze(data,record,previous):
 record=copy.deepcopy(record)
 # A later correction changes the ground truth, never its original prediction.
 if previous.get('native_crop_sha256')==record.get('native_crop_sha256') and 'pre_review_models' in previous:
  record['pre_review_models']=copy.deepcopy(previous['pre_review_models']);return record
 cutoff=min(record['reviewed_epoch'],previous.get('reviewed_epoch',record['reviewed_epoch']))
 sample=record.get('sample_id',record['event_id']);event=record['event_id']
 keys=(event if sample==event else 'review:'+event+':'+sample,'review:'+event+':'+sample)
 frozen=dict(first_review_epoch=cutoff,captured_epoch=None,predictions={})
 with connect(data,timeout=2) as db:
  rows=db.execute('SELECT scored,captured,results FROM prediction_history WHERE id IN (?,?) AND crop=? AND scored<=? ORDER BY scored DESC',(*keys,record.get('native_crop_sha256'),cutoff)).fetchall()
  for scored,captured,serialized in rows:
   for lane,prediction in json.loads(serialized).items():
    if lane not in LANES or lane in frozen['predictions']:continue
    if prediction.get('state')!='ready' or prediction.get('label') not in ('anomalous','not_anomalous'):continue
    if prediction.get('scored_epoch',scored)>cutoff:continue
    frozen['predictions'][lane]=dict(prediction,recorded_epoch=scored)
    if frozen['captured_epoch'] is None:frozen['captured_epoch']=captured
 record['pre_review_models']=frozen
 return record


def commit_review(data,record):
 from observation_metrics import TZ,daylight
 frozen=record.get('pre_review_models',{});stamp=frozen.get('captured_epoch');day=light=None
 if isinstance(stamp,(int,float)) and math.isfinite(stamp) and stamp>0:
  local=datetime.fromtimestamp(stamp,TZ);day=local.date().isoformat();rise,setting=daylight(local.date());light='daytime' if rise<=stamp<setting else 'nighttime'
 else:stamp=None
 with connect(data,timeout=2) as db:
  initialize(db)
  db.execute('INSERT INTO reviewed_prediction_records VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET reviewed=excluded.reviewed,payload=excluded.payload WHERE excluded.reviewed>=reviewed_prediction_records.reviewed',(record.get('sample_id',record['event_id']),record['reviewed_epoch'],json.dumps(record,allow_nan=False)))
  for lane in LANES:
   p=frozen.get('predictions',{}).get(lane,{})
   db.execute('INSERT INTO reviewed_predictions VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id,lane) DO UPDATE SET version=excluded.version,revision=excluded.revision,captured=excluded.captured,day=excluded.day,light=excluded.light,reviewed=excluded.reviewed,prediction=excluded.prediction,label=excluded.label,deleted=excluded.deleted WHERE excluded.reviewed>=reviewed_predictions.reviewed',
    (record.get('sample_id',record['event_id']),lane,p.get('version'),p.get('settings_revision',0),stamp,day,light,record['reviewed_epoch'],p.get('label'),record.get('label'),int(bool(record.get('deleted') or not record.get('human_confirmed')))))


def rates(row):
 total=sum(row[k] for k in ('tp','fp','tn','fn'));negative=row['fp']+row['tn'];positive=row['tp']+row['fn'];alerts=row['tp']+row['fp']
 return dict(row,reviewed=total,negative_reviews=negative,reviewed_alerts=alerts,rate=row['fp']/negative if negative else None,false_alarm_share=row['fp']/alerts if alerts else None,recall=row['tp']/positive if positive else None,accuracy=(row['tp']+row['tn'])/total if total else None)


def period_counts(db,now):
 # All history is needed anyway. Scan in table order instead of looking up
 # every row through the capture-time index and sorting it for each window.
 periods={days:{} for days in (1,7,30,0)}
 windows=[(now-days*86400 if days else 0,models) for days,models in periods.items()]
 rows=db.execute("""
  SELECT lane,version,revision,day,light,prediction,label,captured
  FROM reviewed_predictions NOT INDEXED
  WHERE deleted=0 AND captured BETWEEN ? AND ?
    AND prediction IN ('anomalous','not_anomalous') AND label IN ('anomalous','not_anomalous')
 """,(min(cutoff for cutoff,_ in windows),now))
 for lane,version,revision,day,light,prediction,label,captured in rows:
  outcome=('t' if prediction==label else 'f')+('p' if prediction=='anomalous' else 'n')
  key=(lane,version,revision)
  for cutoff,models in windows:
   if captured<cutoff:continue
   days=models.setdefault(key,{}).setdefault(light,{})
   if day not in days:days[day]=dict(day=day,tp=0,fp=0,tn=0,fn=0)
   days[day][outcome]+=1
 return periods


def model_order(model):
 # Match SQLite GROUP BY order for nullable versions and settings revisions.
 return tuple((v is not None,isinstance(v,str),v) for v in model)


def snapshot(data,now=None):
 now=time.time() if now is None else now;series={};models=state(data)['models']
 def entry(lane,version,revision):
  key=f'{lane}:{version}:{revision}'
  if key not in series:series[key]=dict(key=key,lane=lane,label=LANES[lane],version=version,settings_revision=revision,active=any(m['lane']==lane and m.get('version')==version and m.get('settings_revision',0)==revision for m in models),periods={})
  return series[key]
 for m in models:
  if m.get('available'):entry(m['lane'],m['version'],m.get('settings_revision',0))
 with read_predictions(data) as db:
  missing=db.execute('SELECT COUNT(DISTINCT id) FROM reviewed_predictions WHERE deleted=0 AND prediction IS NULL').fetchone()[0]
  periods=period_counts(db,now)
 # Introduce historical models in the first window where they have predictions.
 for days,by_model in periods.items():
  for model in sorted(by_model,key=model_order):entry(*model)
  for e in series.values():
   lights=by_model.pop((e['lane'],e['version'],e['settings_revision']),{})
   e['periods'][str(days)]={}
   for light in ('daytime','nighttime'):
    points=[rates(v) for _,v in sorted(lights.get(light,{}).items())]
    totals=rates({k:sum(p[k] for p in points) for k in ('tp','fp','tn','fn')})
    e['periods'][str(days)][light]=dict(totals,points=points)
 for e in series.values():
  e['summaries']={period:rates({k:sum(v[k] for v in lights.values()) for k in ('tp','fp','tn','fn')}) for period,lights in e['periods'].items()}
 timelines=[]
 for lane in LANES:
  entry=dict(lane=lane,periods={})
  for period in ('1','7','30','0'):
   entry['periods'][period]={}
   for light in ('daytime','nighttime'):
    days={}
    for e in series.values():
     if e['lane']!=lane:continue
     for p in e['periods'].get(period,{}).get(light,{}).get('points',[]):
      total=days.setdefault(p['day'],dict(day=p['day'],tp=0,fp=0,tn=0,fn=0,models=[]))
      for k in ('tp','fp','tn','fn'):total[k]+=p[k]
      total['models'].append(dict(version=e['version'],revision=e['settings_revision']))
    points=[rates(p) for _,p in sorted(days.items())]
    entry['periods'][period][light]=dict(rates({k:sum(p[k] for p in points) for k in ('tp','fp','tn','fn')}),points=points)
  timelines.append(entry)
 return dict(updated_epoch=now,timelines=timelines,series=list(series.values()),missing_predictions=missing,scope='Predictions recorded before human review; grouped by trained model and decision settings.')
