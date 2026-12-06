"""Pull private field recordings; eviction follows durable verified archival only."""
import argparse,fcntl,hashlib,json,os,plistlib,shlex,shutil,subprocess,tarfile,time
from pathlib import Path
from capacity_retention import fingerprint,save
from archive_pool import available, choose_store, destinations, signature, writer_slot

def verify_archive(path,unit):
    expected={e['path']:e for e in unit['files']};seen=set()
    with tarfile.open(path) as t:
        for m in t:
            if m.name not in expected or m.name in seen or not (m.isfile() or m.islnk()):raise ValueError('Unexpected archive member')
            if m.islnk() and m.linkname not in expected:raise ValueError('Unsafe archive link')
            h=hashlib.sha256();size=0
            with t.extractfile(m) as f:
                for b in iter(lambda:f.read(8*1024**2),b''):h.update(b);size+=len(b)
            if size!=expected[m.name]['bytes'] or h.hexdigest()!=expected[m.name]['sha256']:raise ValueError('Archive checksum mismatch')
            seen.add(m.name)
    if seen!=set(expected):raise ValueError('Incomplete archive')

def run(cfg):
    stores=destinations(cfg)
    primary=Path(stores[0]['root'])
    if 'state_dir' not in cfg and not available(stores[0]):
        raise OSError('Primary archive offline and no independent state directory configured')
    state=Path(cfg.get('state_dir',primary))
    state.mkdir(parents=True,exist_ok=True)
    def command(args,output=None):
        return subprocess.run([cfg['local_python'],cfg['ssh_helper'],shlex.join(args)],stdout=output or subprocess.PIPE,check=True,timeout=3600).stdout
    def remote(action,extra=None,output=None):
        return command([cfg['field_python'],cfg['field_script'],action]+(extra or []),output)
    def readback(key,folder,unit):
        entry=min((e for e in unit['files'] if e['bytes']>0),key=lambda e:e['bytes'])
        with tarfile.open(folder/'recording.tar','r:') as bundle, bundle.extractfile(entry['path']) as member:
            member.seek(max(0,entry['bytes']-1024**2))
            digest=hashlib.sha256(member.read(1024**2)).hexdigest()
        value=json.loads(command([cfg['field_python'],str(Path(cfg['field_script']).with_name('archive_probe.py')),key,digest,'--root',cfg.get('field_root','/Volumes/UFO-Field')]))
        if value.get('fingerprint')!=key or not value.get('verified'):raise ValueError('Field restore path unverified')
        return value
    with (state/'receiver.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:status=json.loads(remote('status'))
        except (subprocess.SubprocessError,OSError,ValueError):
            save(state/'status.json',dict(epoch=time.time(),phase='field_offline_retry_pending'))
            raise
        archived=[];errors=[];attempted=set();deadline=time.monotonic()+cfg.get('cycle_seconds',240)
        def progress(phase,session=None):
            row=dict(epoch=time.time(),phase=phase,current_session=session,field=status,archived=archived,errors=errors)
            save(state/'status.json',row)
            if primary!=state and available(stores[0]):save(primary/'status.json',row)
        progress('offloading' if status['offloading'] else 'idle')
        while status['offloading'] and time.monotonic()<deadline:
            candidates=[sid for sid in status['candidates'] if sid not in attempted]
            if not candidates:break
            for sid in candidates:
                attempted.add(sid)
                try:
                    progress('transferring',sid)
                    unit=json.loads(remote('inventory',['--session',sid]));key=fingerprint(unit)
                    required=sum(e['bytes']+1024 for e in unit['files'])+10240
                    store=choose_store(stores,key,required,cfg['archive_reserve_gib']*1024**3,cfg.get('io_lock_dir'))
                    with writer_slot(cfg.get('io_lock_dir'),store['volume']):
                        if not available(store):raise OSError('Archive disconnected')
                        dest=Path(store['root']);dest.mkdir(exist_ok=True)
                        folder=dest/key
                        if folder.is_symlink():raise ValueError('Unsafe archive folder')
                        folder.mkdir(exist_ok=True);target=folder/'recording.tar'
                        if not target.exists():
                            if shutil.disk_usage(store['volume']).free < required+cfg['archive_reserve_gib']*1024**3:
                                raise OSError('Archive operating reserve reached')
                            partial=folder/'recording.partial'
                            try:
                                with partial.open('wb') as f:
                                    remote('export',['--session',sid],f);f.flush();os.fsync(f.fileno())
                                verify_archive(partial,unit)
                                partial.replace(target)
                            finally:partial.unlink(missing_ok=True)
                        else:verify_archive(target,unit)
                        save(folder/'manifest.json',unit)
                        save(folder/'receipt.json',dict(verified=True,fingerprint=key,epoch=time.time(),session=sid,archive_signature=signature(target)))
                    readback(key,folder,unit)
                    result=json.loads(remote('evict',['--session',sid,'--receipt',key]));archived.append(dict(session=sid,result=result))
                    progress('verified',sid)
                except (subprocess.SubprocessError,OSError,ValueError,tarfile.TarError) as exc:
                    errors.append(dict(session=sid,error=str(exc)));progress('retry_pending',sid)
                if time.monotonic()>=deadline:break
            status=json.loads(remote('status'))
        # Existing direct archives predate bridge receipts. Audit at most one per cycle.
        if not archived and time.monotonic()<deadline:
            audit_one(stores,state,readback)
        progress('retry_pending' if errors else 'awaiting_eligible_data' if status['offloading'] and not status['candidates'] else 'offloading' if status['offloading'] else 'idle')
        print(json.dumps(dict(offloading=status['offloading'],free_bytes=status['free_bytes'],archived=len(archived),errors=errors)),flush=True)

def audit_one(stores,state,readback):
    ledger=state/'restore-drills.json'
    history=json.loads(ledger.read_text()) if ledger.exists() else {}
    if history and max(row['epoch'] for row in history.values())>time.time()-900:return
    pending=[]
    for store in stores:
        if not available(store):continue
        for receipt in Path(store['root']).glob('*/receipt.json'):
            key=receipt.parent.name
            if len(key)!=64 or receipt.parent.is_symlink():continue
            stamp=history.get(key,{}).get('epoch',0)
            interval=3600 if history.get(key,{}).get('error') else 30*86400
            if stamp<time.time()-interval:pending.append((stamp,receipt))
    if not pending:return
    _,receipt=min(pending)
    folder=receipt.parent;key=folder.name
    try:
        unit=json.loads((folder/'manifest.json').read_text())
        old=json.loads(receipt.read_text());archive=folder/'recording.tar'
        if fingerprint(unit)!=key or not old.get('verified') or old.get('fingerprint')!=key or archive.is_symlink():
            raise ValueError('Invalid legacy receipt')
        try:
            verify_archive(archive,unit)
        except (ValueError,OSError,tarfile.TarError):
            old.pop('archive_signature',None)
            save(receipt,old)
            raise
        save(receipt,dict(old,archive_signature=signature(archive)))
        history[key]=dict(epoch=time.time(),readback=readback(key,folder,unit))
    except (ValueError,OSError,subprocess.SubprocessError,tarfile.TarError) as exc:
        history[key]=dict(epoch=time.time(),error=str(exc))
    save(ledger,history)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);args=p.parse_args();run(json.loads(Path(args.config).read_text()))
