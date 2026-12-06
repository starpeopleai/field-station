"""Scheduled review-driven training with immutable datasets and guarded promotion."""
import argparse,fcntl,hashlib,json,os,re,shlex,subprocess,sys,tarfile,time
from pathlib import Path
from dataset import build

def read(p,default=None):
 try:return json.loads(Path(p).read_text())
 except FileNotFoundError:return default

def save(p,d):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix('.tmp')
 with tmp.open('w') as f:json.dump(d,f);f.flush();os.fsync(f.fileno())
 tmp.replace(p)

class Controller:
 def __init__(self,cfg):
  if cfg.get('storage_volume'):
   volume=Path(cfg['storage_volume'])
   if not volume.is_mount() or not Path(cfg['root']).resolve().is_relative_to(volume.resolve()):raise ValueError('HQ training volume unavailable')
   if (volume/'.training-volume').read_text().strip()!=cfg['storage_volume_id']:raise ValueError('Wrong HQ training volume')
  self.c=cfg;self.root=Path(cfg['root']).resolve();self.app=cfg['remote_app'];self.python=cfg['remote_python'];self.code=Path(__file__).resolve().parent;self.state=read(self.root/'status.json',{});self.recipe=hashlib.sha256(b''.join((self.code/name).read_bytes() for name in ('train_candidate.py','vision_features.py','training_policy.py','evaluate_candidate.py','training_benchmark.py','native_feature_worker.swift','refine_candidate.py','binary_refinement.py','correction_experiment.py','recording_balance.py','human_nonlinear.py','human_head.py','prospective.py','dataset.py','../classification_taxonomy.py','../binary_decision.py'))+json.dumps({'training_strategy':cfg.get('training_strategy','recording_balanced')},sort_keys=True).encode()).hexdigest()
 def remote(self,args,**kwargs):
  transport=self.c.get('ssh_command',['ssh','-o','BatchMode=yes','-o','ConnectTimeout=10',self.c['host']])
  return subprocess.run([*transport,shlex.join(map(str,args))],check=True,**kwargs)
 def rpc(self,script,*args,timeout=360):
  status_call=script=='deploy.py' and args==('status',)
  attempts=3 if status_call else 1
  for attempt in range(attempts):
   try:return json.loads(self.remote([self.python,self.app+'/uap-lab/auto_training/'+script,*args],capture_output=True,text=True,timeout=min(timeout,30) if status_call else timeout).stdout)
   except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as exc:
    if (isinstance(exc,subprocess.CalledProcessError) and exc.returncode!=255) or attempt+1>=attempts:raise
    time.sleep(2)
 def mark(self,phase,**fields):
  if 'completed_fingerprint' in fields:fields['completed_recipe']=self.recipe
  self.state.update(phase=phase,updated_epoch=time.time(),**fields);save(self.root/'status.json',self.state)
  if getattr(self,'run_folder',None):
   save(self.run_folder/'run-outcome.json',dict(phase=phase,updated_epoch=self.state['updated_epoch'],reason=self.state.get('reason'),examples=self.state.get('examples'),active_version=self.state.get('active_version'),request_id=getattr(self,'manual_request_id',None)))
  try:self.remote([self.python,self.app+'/uap-lab/auto_training/manual_training.py','progress','--json',json.dumps(dict(phase=phase,reason=self.state.get('reason')))],capture_output=True,text=True,timeout=10)
  except Exception:pass # Status delivery must never invalidate an evaluated model.
 def snapshot(self):
  # A manual retry resumes its immutable dataset, not reviews arriving later.
  previous=getattr(self,'resume_state',{})
  if getattr(self,'manual_request_id',None) and previous.get('training_request_id')==self.manual_request_id and previous.get('training_recipe')==self.recipe:
   folder=Path(previous.get('run_directory') or '/nonexistent')
   fp=previous.get('fingerprint','')
   if re.fullmatch('[a-f0-9]{64}',fp) and (folder/'candidate-policy.json').is_file() and (folder/'dataset.json').is_file() and (self.root/'reviews'/fp/'reviews.json').is_file():
    return dict(fingerprint=fp,examples=previous['examples'])
  args=('--lab',self.c['remote_lab'],'--out',self.app+'/auto-training/exports')
  if not getattr(self,'manual_request_id',None):
   return self.rpc('snapshot.py',*args,timeout=self.c.get('snapshot_timeout_seconds',1800))
  last_contact=time.monotonic()
  while True:
   try:
    state=self.rpc('snapshot_job.py',*args,'--request',self.manual_request_id,timeout=30)
   except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as exc:
    if isinstance(exc,subprocess.CalledProcessError) and exc.returncode!=255:raise
    if time.monotonic()-last_contact>=300:raise
   else:
    last_contact=time.monotonic()
    if state['phase']=='complete':
     return dict(fingerprint=state['fingerprint'],examples=state['examples'])
    if state['phase']!='preparing':
     raise RuntimeError(state.get('error') or 'Unexpected review snapshot status')
   time.sleep(15)
 def reviews_still_valid(self,fp,reviews):
  current=self.snapshot()
  if current['fingerprint']==fp:return True
  if not hasattr(self,'provisional_slot') and not hasattr(self,'manual_request_id'):return False
  from provisional import compatible_reviews
  fresh=current['fingerprint']
  if not re.fullmatch('[a-f0-9]{64}',fresh):raise ValueError('Invalid review snapshot')
  newest=json.loads(self.remote(['cat',self.app+'/auto-training/exports/'+fresh+'/reviews.json'],capture_output=True,text=True,timeout=30).stdout)
  return compatible_reviews(read(reviews/'reviews.json')['samples'],newest['samples'])
 def download(self,remote,paths,target):
  target.mkdir(parents=True,exist_ok=True);archive=self.root/'download.tar.gz'
  reviews_transfer=paths==['reviews.json','images']
  timeout=self.c.get('review_transfer_timeout_seconds',7200) if reviews_transfer else 300
  with archive.open('wb') as f:self.remote(['tar','-czf','-','-C',remote,*paths],stdout=f,timeout=timeout)
  with tarfile.open(archive) as tar:tar.extractall(target,filter='data')
  archive.unlink()
  if (target/'images').is_dir():
   from training_storage import deduplicate
   try:deduplicate((target/'images').glob('*.png'),self.root.parent/'training-objects')
   except BlockingIOError:pass  # The maintenance pass will deduplicate these after training.
 def run_script(self,script,args,folder):
  with (folder/(script+'.log')).open('a') as log:subprocess.run([self.c['training_python'],str(self.code/script),*map(str,args)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=3600)
 def monitor(self,folder,version,before):
  import math
  started=time.monotonic();deadline=started+180;restart_delay=None;last=None;stable_since=None;last_progress=None;last_sample=None;samples=[]
  baseline=float(before.get('latency_seconds') or 0)
  if not math.isfinite(baseline) or baseline<0:baseline=0
  reason='Waiting for the model runtime'
  while time.monotonic()<deadline:
   time.sleep(5)
   health=self.rpc('deploy.py','status')['health'];now=time.monotonic();seq=health.get('last_sequence')
   if last_sample is not None and now-last_sample>=30:
    stable_since=None;last=None;last_progress=None
   last_sample=now
   age=time.time()-float(health.get('updated_epoch') or 0)
   latency=health.get('latency_seconds');fresh=0<=age<30
   valid_latency=isinstance(latency,(float,int)) and math.isfinite(latency) and latency>=0
   current=health.get('model')==version and fresh and not health.get('error') and valid_latency and seq is not None
   # Capture continues during a graceful checkpoint/restart. That queue growth
   # is restart downtime, not slower inference by the new model. Freeze the
   # allowance on its first fresh report; never expand it to hide later lag.
   if current and restart_delay is None:restart_delay=now-started
   limit=max(5,baseline+(restart_delay or 0)+5)
   # Manual deployment proves that the requested model runs; existing capture
   # backlog is operational telemetry, not permission to reject that model.
   healthy=current and (hasattr(self,'manual_request_id') or latency<=limit)
   position=(health.get('generation'),seq)
   advancing=last is not None and position[0]==last[0] and seq is not None and seq>last[1]
   paused=health.get('phase')=='capture_paused' and health.get('runtime_ready') is True and health.get('model')==version and fresh and not health.get('error')
   if paused:healthy=True
   # Polls can be faster than recognition checkpoints. A repeated fresh
   # report is not a stall: require recent monotonic progress across the
   # stable window instead of a new sequence number on every poll.
   continuous=healthy and last is not None and position[0]==last[0] and seq is not None and seq>=last[1]
   if healthy and advancing:last_progress=now
   # Match release() freshness; accept only on a newly advancing report.
   progress_recent=continuous and last_progress is not None and now-last_progress<30
   if paused or progress_recent:
    if stable_since is None:stable_since=now
   else:stable_since=None
   if not continuous:last_progress=None
   if healthy:last=position
   else:last=None
   reason=('Model runtime not fresh or reports an error' if not current else
           f'Recognition delay {latency:.1f}s exceeds restart-adjusted limit {limit:.1f}s' if not healthy else
           'Waiting for sustained advancing recognition')
   samples.append(dict(elapsed_seconds=now-started,health=health,latency_limit_seconds=limit,healthy=healthy,reason=reason,progress_age_seconds=None if last_progress is None else now-last_progress))
   report=dict(version=version,baseline_health=before,restart_delay_seconds=restart_delay,samples=samples,passed=stable_since is not None and now-stable_since>=30 and (paused or advancing))
   if getattr(self,'run_folder',None):save(self.run_folder/'deployment-health.json',report)
   if report['passed']:return
  raise RuntimeError('Model runtime verification failed: '+reason)

 def complete_activation(self):
  version=self.state['candidate_version'];fp=self.state['fingerprint']
  self.mark('deployed',manual_activation_pending=False,deployed_fingerprint=fp,deployed_recipe=self.state['training_recipe'],active_version=version,completed_fingerprint=fp,deployed_epoch=time.time(),reason=None,pending_release=dict(version=version,previous_version=self.state['baseline_version'],labels=self.state['labels'],deployed_epoch=time.time(),clear_candidate_backlog=bool(self.state.get('manual_request_id'))))
  self.notify_release()
 def retry_manual_activation(self):
  self.manual_request_id=self.state['manual_request_id'];self.run_folder=Path(self.state['run_directory'])
  folder=self.state['remote_candidate'];version=self.state['candidate_version']
  try:
   current=self.rpc('deploy.py','status')
   # Activation is idempotent and preserves the original previous-model config.
   self.rpc('deploy.py','activate','--folder',folder)
   self.monitor(folder,version,current['health'])
  except Exception as exc:
   self.mark('activation_pending',reason='Model trained; activation will retry: '+str(exc),manual_activation_pending=True)
   return
  self.complete_activation()
 def recover(self):
  if self.state.get('manual_activation_pending') and self.state.get('phase') in ('activating','activation_pending'):
   self.retry_manual_activation();return True
  if self.state.get('phase')!='activating':return False
  folder=self.state['remote_candidate'];self.rpc('deploy.py','rollback','--folder',folder)
  self.mark('rolled_back',reason='Interrupted activation recovered',completed_fingerprint=self.state['fingerprint'])
  return False
 def notify_release(self):
  pending=self.state.get('pending_release')
  if not pending:return
  self.rpc('deploy.py','release','--folder',self.state['remote_candidate'],'--metadata',json.dumps(pending))
  if self.c.get('model_publication',{}).get('enabled'):
   from model_publication import enqueue
   enqueue(self.c,self.state['run_directory'],pending)
  cleanup=dict(complete=True,policy='capacity_verified_offload',reason='Independent capacity retention worker owns cleanup') if self.c.get('capacity_retention') else self.rpc('provisional_station.py','--release',pending['version'])
  if not cleanup.get('complete'):raise RuntimeError('Release backlog cleanup is incomplete')
  self.mark(self.state['phase'],pending_release=None,release_cleanup=cleanup,release_notice_queued_epoch=time.time())
 def tick(self):
  self.resume_state=dict(self.state)
  self.notify_release()
  if self.recover():return
  self.mark('snapshot',reason='Preparing the training dataset.',candidate_version=None,run_directory=None)
  snapshot=self.snapshot();fp=snapshot['fingerprint']
  if not re.fullmatch('[a-f0-9]{64}',fp):raise ValueError('Invalid snapshot identity')
  if not hasattr(self,'provisional_slot') and not hasattr(self,'manual_request_id') and fp==self.state.get('completed_fingerprint') and self.recipe==self.state.get('completed_recipe'):return
  self.mark('snapshot',fingerprint=fp,examples=snapshot['examples'],reason=None,training_recipe=self.recipe,candidate_version=None,run_directory=None)
  reviews=self.root/'reviews'/fp
  if not (reviews/'reviews.json').exists():
   from tempfile import TemporaryDirectory
   reviews.parent.mkdir(parents=True,exist_ok=True)
   with TemporaryDirectory(dir=reviews.parent) as temporary:
    staged=Path(temporary)/'reviews'
    self.download(self.app+'/auto-training/exports/'+fp,['reviews.json','images'],staged)
    if read(staged/'reviews.json')['fingerprint']!=fp:raise ValueError('Downloaded review snapshot identity changed')
    if reviews.exists():reviews.rename(reviews.with_name(fp+'.incomplete.'+str(time.time_ns())))
    staged.rename(reviews)
  from collections import Counter
  self.mark('building',labels=dict(Counter(r['label'] for r in read(reviews/'reviews.json')['samples'])))
  run_key=fp+self.recipe+(str(self.c['provisional']['start_epoch'])+':'+str(self.provisional_slot) if hasattr(self,'provisional_slot') else '')+(':manual:'+self.manual_request_id if hasattr(self,'manual_request_id') else '')
  run_id=hashlib.sha256(run_key.encode()).hexdigest();folder=self.root/'runs'/run_id
  if not (folder/'dataset.json').exists():
   # An interrupted build cannot be mistaken for a complete immutable dataset.
   if folder.exists():folder.rename(folder.with_name(run_id+'.incomplete.'+str(time.time_ns())))
   built=build(self.root/'baseline/dataset-001',reviews,folder,self.root/'split-ledger.json',progress=lambda message:self.mark('building',reason=message),image_pool=self.root.parent/'training-objects')
   built.update(training_strategy=self.c.get('training_strategy','recording_balanced'),training_recipe=self.recipe,fingerprint=hashlib.sha256((built['fingerprint']+run_key).encode()).hexdigest());save(folder/'dataset.json',built)
  dataset=read(folder/'dataset.json')
  self.run_folder=folder
  self.state['deferred_labels']=dataset.get('deferred',[])
  self.state['human_training_counts']=dataset.get('human_training_counts',{})
  self.state['validation_limits']=dataset.get('validation_limits',[])
  if dataset['blockers']:
   self.mark('waiting_for_data',reason=dataset['blockers'],completed_fingerprint=fp);return
  self.mark('training',reason=None,candidate_version=dataset['fingerprint'],run_directory=str(folder),training_request_id=getattr(self,'manual_request_id',None))
  if not (folder/'candidate-policy.json').exists():self.run_script('train_candidate.py',['--folder',folder,'--lock',self.root/'training.lock'],folder)
  active=self.rpc('deploy.py','status');baseline=self.root/'incumbents'/active['version']
  if not (baseline/'candidate-policy.json').exists():
   # Package and policy may have different names/directories; normalize locally.
   for source,name in ((active['package'],'candidate.mlpackage'),(active['policy'],'candidate-policy.json')):
    p=Path(source);self.download(str(p.parent),[p.name],baseline)
    if p.name!=name:(baseline/p.name).rename(baseline/name)
  weights=baseline/'candidate-weights.pt'
  if not weights.exists():self.download(str(Path(active['package']).parent),['candidate-weights.pt'],baseline)
  manual=hasattr(self,'manual_request_id')
  if not manual:
   self.mark('refining_class_corrections',baseline_version=active['version'],active_version=active['version'])
   try:self.run_script('refine_candidate.py',['--folder',folder,'--baseline',baseline],folder)
   except subprocess.CalledProcessError:
    decision=read(folder/'refinement-decision.json',{})
    if decision.get('state') not in ('not_promoted','waiting_for_data'):raise
    self.mark('evaluating',baseline_version=active['version'])
    self.run_script('evaluate_candidate.py',['--folder',folder,'--baseline-package',baseline/'candidate.mlpackage','--baseline-policy',baseline/'candidate-policy.json'],folder)
    self.mark('not_promoted',reason=decision['reason'],completed_fingerprint=fp,active_version=active['version']);return
  self.mark('evaluating',baseline_version=active['version'])
  self.run_script('evaluate_candidate.py',['--folder',folder,'--baseline-package',baseline/'candidate.mlpackage','--baseline-policy',baseline/'candidate-policy.json'],folder)
  report=read(folder/'promotion-evaluation.json')
  # Manual runs release their immutable snapshot; later reviews belong to the next run.
  if not manual and not self.reviews_still_valid(fp,reviews):
   self.mark('superseded',reason='New or corrected reviews arrived during training',completed_fingerprint=fp);return
  if manual:
   from manual_release import authorize
   report=authorize(report,self.manual_request_id)
   save(folder/'promotion-evaluation.json',report)
  if not manual and not report['passed']:
   self.mark('rejected',reason=report['reasons'],completed_fingerprint=fp);return
  if not manual and not report.get('improved',True):
   self.mark('validated_no_improvement',reason='Candidate passed nonregression but did not improve held-out predictions; retaining active model',completed_fingerprint=fp,active_version=active['version']);return
  if not manual and hasattr(self,'provisional_slot') and fp==self.state.get('deployed_fingerprint') and self.recipe==self.state.get('deployed_recipe'):
   self.mark('validated_unchanged',reason='Retraining validated; labels and recipe unchanged, retaining the active model',completed_fingerprint=fp,active_version=active['version']);return
  remote=self.app+'/auto-training/candidates/'+dataset['fingerprint'];archive=self.root/'candidate.tar.gz'
  files=['candidate.mlpackage','candidate-weights.pt','candidate-policy.json','promotion-evaluation.json','runtime-probe.json']+[r['image'] for r in read(folder/'runtime-probe.json')]
  with tarfile.open(archive,'w:gz') as tar:
   for name in dict.fromkeys(files):tar.add(folder/name,arcname=name)
  self.remote(['mkdir','-p',remote],timeout=30)
  with archive.open('rb') as f:self.remote(['tar','-xzf','-','-C',remote],stdin=f,timeout=300)
  archive.unlink();self.rpc('deploy.py','prepare','--folder',remote)
  # Manual runs release their immutable snapshot; later reviews belong to the next run.
  if not manual and not self.reviews_still_valid(fp,reviews):
   self.mark('superseded',reason='Reviews changed before activation',completed_fingerprint=fp);return
  self.mark('activating',remote_candidate=remote,manual_activation_pending=manual,manual_request_id=getattr(self,'manual_request_id',None))
  if manual:
   self.retry_manual_activation();return
  try:
   before_activation=self.rpc('deploy.py','status')['health']
   self.rpc('deploy.py','activate','--folder',remote)
   self.monitor(remote,dataset['fingerprint'],before_activation)
  except Exception as exc:
   self.rpc('deploy.py','rollback','--folder',remote)
   self.mark('rolled_back',completed_fingerprint=fp,reason='Activation or health check failed: '+str(exc));raise
  self.mark('deployed',deployed_fingerprint=fp,deployed_recipe=self.recipe,active_version=dataset['fingerprint'],completed_fingerprint=fp,deployed_epoch=time.time(),reason=None,pending_release=dict(version=dataset['fingerprint'],previous_version=active['version'],labels=self.state['labels'],deployed_epoch=time.time(),clear_candidate_backlog=hasattr(self,'manual_request_id')))
  self.notify_release()

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);a=p.parse_args();c=Controller(read(a.config));c.root.mkdir(parents=True,exist_ok=True)
 with (c.root/'controller.lock').open('a') as lock:
  try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except BlockingIOError:sys.exit(0)
  manual={}
  try:
   manual=c.rpc('manual_training.py','claim')
   if manual:
    c.manual_request_id=manual['id']
    if c.c.get('cascade',{}).get('enabled'):
     from cascade import run_manual
     run_manual(c,manual)
    else:c.tick()
   else:
    from provisional import tick
    tick(c)
  except Exception as exc:
   if c.state.get('pending_release'):c.mark(c.state['phase'],notification_error=str(exc))
   elif c.state.get('phase') not in ('activating','activation_pending','rolled_back'):c.mark('error',reason=str(exc))
   raise
  finally:
   if manual and not c.state.get('manual_activation_pending'):
    from cascade import pending
    if not c.c.get('cascade',{}).get('enabled') or not pending(c,manual['id']):
     cycle=read(c.root/'cascades'/(manual['id']+'.json'),{}) if c.c.get('cascade',{}).get('enabled') else {}
     result=dict(phase=('cascade_complete' if cycle.get('phase')=='complete' else 'cascade_partial') if cycle else c.state.get('phase','error'),reason=cycle.get('reason') if cycle else c.state.get('reason'))
     c.rpc('manual_training.py','finish','--id',manual['id'],'--json',json.dumps(result))
   try:
    from metrics import publish
    publish(c)
   except Exception as exc:print('Metrics publication failed: '+str(exc),file=sys.stderr)
