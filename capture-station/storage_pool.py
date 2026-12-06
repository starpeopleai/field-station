"""Place new capture generations on verified external volumes with headroom."""
import fcntl,json,os,shutil
from pathlib import Path

def atomic(path,value):
 tmp=path.with_name(path.name+'.pool-tmp')
 with tmp.open('w') as f:json.dump(value,f);f.flush();os.fsync(f.fileno())
 tmp.replace(path)

def verified(spec):
 volume=Path(spec['volume'])
 try:return volume.is_mount() and (volume/'.field-spool-volume').read_text().strip()==spec['identity']
 except OSError:return False

def options(root,cfg):
 root=Path(root)
 minimum=cfg.get('minimum_free_bytes',2*1024**3)
 early=max(minimum,cfg.get('rotation_free_bytes',minimum))
 rows=[]
 def add(path,spec):
  usage=shutil.disk_usage(path)
  if usage.free>=minimum:
   rows.append(dict(path=path,spec=spec,free=usage.free,ratio=usage.free/usage.total,
                    healthy=usage.free>=early,preferred=str(path)==cfg.get('preferred_volume')))
 if cfg.get('allow_primary_capture',True) and root.parent.is_mount() and (root.parent/'.field-station-volume').is_file():add(root,None)
 for spec in cfg.get('volumes',[]):
  if verified(spec):add(Path(spec['volume']),spec)
 return rows


def destination(rows,cfg):
 if not rows:return None
 healthy=[r for r in rows if r['healthy']]
 if not healthy:return max(rows,key=lambda r:r['free'])
 if not cfg.get('preferred_volume'):
  primary=next((r for r in healthy if r['spec'] is None),None)
  if primary and primary['ratio']>=1-cfg.get('spill_used_fraction',.7):return primary
 return max(healthy,key=lambda r:(r['preferred'],r['ratio']))


def allocate(root,name):
 root=Path(root);station=root.parent;config=station/'capture-storage-pool.json';logical=root/name
 if not config.exists():logical.mkdir(mode=0o700);return logical
 cfg=json.loads(config.read_text())
 choice=destination(options(root,cfg),cfg)
 if choice is None:raise OSError('Capture storage pool has no available verified external volume')
 spec=choice['spec']
 if spec is None:logical.mkdir(mode=0o700);return logical
 volume=choice['path'];target=volume/'field-hot/capture-spool'/name
 target.mkdir(parents=True,mode=0o700)
 policy=station/'retention-policy.json'
 try:
  with (station/'capture-storage-pool.lock').open('a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   value=json.loads(policy.read_text());value.setdefault('storage_aliases',{})['capture-spool/'+name]=dict(volume=str(volume),target=str(target),identity=spec['identity']);atomic(policy,value)
   logical.symlink_to(target)
 except Exception:
  target.rmdir();raise
 return logical

def rotation_target(root,current):
 """Rotate only when the next allocation can improve the current generation."""
 root=Path(root);config=root.parent/'capture-storage-pool.json'
 if not current or not config.exists():return None
 cfg=json.loads(config.read_text());current=Path(current).resolve()
 rows=options(root,cfg)
 choice=destination(rows,cfg)
 if choice is None or current.is_relative_to(choice['path'].resolve()):return None
 own=next((r for r in rows if current.is_relative_to(r['path'].resolve())),None)
 if own and own['healthy']:
  if not choice['preferred'] or choice['ratio']<=1-cfg.get('spill_used_fraction',.7):return None
 elif own and not choice['healthy']:
  # Keep capturing on the emergency tier until a meaningfully better drive exists.
  if choice['free']-own['free']<cfg.get('rotation_hysteresis_bytes',2*1024**3):return None
 return str(choice['path'])
