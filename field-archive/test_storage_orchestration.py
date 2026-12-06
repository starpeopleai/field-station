import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import archive_pool as pool
import archive_probe
import capacity_receiver as receiver
import field_housekeeping as housekeeping
import storage_pool


class RoutingTests(unittest.TestCase):
    def test_spills_and_returns_without_flapping_or_stranding_emergency_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            primary=Path(tmp)/'primary';root=primary/'spool';root.mkdir(parents=True)
            buffer=Path(tmp)/'buffer';buffer.mkdir()
            (primary/'.field-station-volume').touch()
            (buffer/'.field-spool-volume').write_text('id')
            cfg=dict(preferred_volume=str(buffer),volumes=[dict(volume=str(buffer),identity='id')],
                     minimum_free_bytes=2,rotation_free_bytes=32,rotation_hysteresis_bytes=8,spill_used_fraction=.85)
            (primary/'capture-storage-pool.json').write_text(json.dumps(cfg))
            from collections import namedtuple
            Usage=namedtuple('Usage','total used free')
            free={root:70,buffer:31}
            with patch.object(Path,'is_mount',return_value=True),patch.object(storage_pool.shutil,'disk_usage',side_effect=lambda p:Usage(1000,1000-free[p],free[p])):
                self.assertEqual(storage_pool.rotation_target(root,buffer/'run-a'),str(root))
                self.assertEqual(storage_pool.allocate(root,'run-b'),root/'run-b')
                free[buffer]=40
                self.assertIsNone(storage_pool.rotation_target(root,root/'run-b'))
                free[buffer]=220
                self.assertEqual(storage_pool.rotation_target(root,root/'run-b'),str(buffer))
                free[root]=23;free[buffer]=20
                self.assertIsNone(storage_pool.rotation_target(root,buffer/'run-a'))
                self.assertEqual(storage_pool.allocate(root,'run-c'),root/'run-c')
                free[root]=1;free[buffer]=1
                with self.assertRaises(OSError):storage_pool.allocate(root,'run-d')

    def test_archive_reserve_and_offline_failover(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            stores=[dict(volume=name,root=str(Path(tmp)/name)) for name in ['one','two']]
            with patch.object(pool,'available',return_value=True),patch.object(pool.shutil,'disk_usage',side_effect=lambda v:SimpleNamespace(free={'one':69,'two':100}[v])):
                self.assertEqual(pool.choose_store(stores,'a'*64,10,60),stores[1])
                with self.assertRaises(OSError):pool.choose_store(stores,'a'*64,45,60)
            with patch.object(pool,'available',return_value=False):
                with self.assertRaises(OSError):pool.choose_store(stores,'a'*64,1,0)
            self.assertFalse(any(Path(tmp).iterdir()))

    def test_unreachable_restore_never_evicts_and_retries_verified_package(self):
        import shlex
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vol=root/'vol';vol.mkdir()
            cfg=dict(archive_volume=str(vol),archive_uuid='id',archive_reserve_gib=0,state_dir=str(root/'state'),
                     field_python='python',field_script='field.py',field_root='field',local_python='x',ssh_helper='y')
            body=b'recorded';unit=dict(session='one',files=[dict(path='video',bytes=len(body),sha256=hashlib.sha256(body).hexdigest())])
            calls=[];fail=[True]
            def remote(args,stdout,**kwargs):
                words=shlex.split(args[-1]);op=words[2];calls.append(words)
                if words[1].endswith('archive_probe.py'):
                    if fail[0]:raise OSError('link offline')
                    data=dict(verified=True,fingerprint=receiver.fingerprint(unit))
                elif op=='export':
                    with tarfile.open(fileobj=stdout,mode='w') as bundle:
                        item=tarfile.TarInfo('video');item.size=len(body);bundle.addfile(item,io.BytesIO(body))
                    data={}
                elif op=='inventory':data=unit
                elif op=='evict':data=dict(unlinked_files=1)
                else:data=dict(offloading=True,free_bytes=100,candidates=['one'])
                return subprocess.CompletedProcess(args,0,json.dumps(data).encode())
            with patch.object(pool,'available',return_value=True),patch.object(receiver,'available',return_value=True),patch.object(receiver.subprocess,'run',side_effect=remote),patch.object(receiver,'audit_one'):
                receiver.run(cfg)
                self.assertNotIn('evict',[c[2] for c in calls])
                fail[0]=False;receiver.run(cfg)
            self.assertEqual([c[2] for c in calls].count('export'),1)
            self.assertEqual([c[2] for c in calls].count('evict'),1)


class CleanupTests(unittest.TestCase):
    def test_preserves_only_copy_recent_open_and_unrelated_files(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            r=Path(tmp);(r/'.field-station-volume').write_text('field')
            (r/'capture-storage-pool.json').write_text('{"volumes":[]}')
            files=[]
            for i in range(4):
                d=r/'review-playback'/'collection'/format(i,'032x');d.mkdir(parents=True)
                p=d/'playback.mp4';p.write_bytes(b'playback');files.append(p)
                if i!=0:(d/'review.mp4').write_bytes(b'original')
                if i!=1:os.utime(p,(1,1))
            cache=r/'station-runtime/review-cache';cache.mkdir(parents=True)
            stale=cache/('a'*64+'.'+'b'*32+'.tmp');stale.write_bytes(b'stale');os.utime(stale,(1,1))
            unknown=cache/'unknown.tmp';unknown.touch()
            cfg=dict(root=str(r),ffprobe='ffprobe',identity='field',start_gib=96,target_gib=128,batch_gib=2,minimum_age_hours=24)
            with patch.object(Path,'is_mount',return_value=True),patch.object(housekeeping.shutil,'disk_usage',return_value=SimpleNamespace(free=10)),patch.object(housekeeping,'open_paths',return_value={str(files[2].resolve())}),patch.object(housekeeping,'playable',return_value=True):
                rows=housekeeping.clean(cfg,{})
                self.assertEqual(rows[str(r)]['removed_files'],2)
                self.assertTrue(all(p.exists() for p in files[:3]))
                self.assertTrue(unknown.exists());self.assertFalse(stale.exists());self.assertFalse(files[3].exists())
                self.assertTrue(files[3].with_name('review.mp4').exists())


class RestoreTests(unittest.TestCase):
    def test_full_member_checksum_and_publish_without_overwrite(self):
        import restore_member
        body=b'recorded journal'
        unit=dict(files=[dict(path='partitions/1.sqlite',bytes=len(body),sha256=hashlib.sha256(body).hexdigest())])
        key=receiver.fingerprint(unit)
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'journal.sqlite'
            def attempt(payload):
                with patch.object(restore_member,'urlopen',side_effect=[io.BytesIO(json.dumps(unit).encode()),io.BytesIO(payload)]):
                    return restore_member.restore(dict(url='http://archive',token='fixture'),key,'partitions/1.sqlite',target)
            with self.assertRaises(ValueError):attempt(b'damaged journal')
            self.assertEqual(list(Path(tmp).iterdir()),[])
            self.assertEqual(attempt(body)['bytes'],len(body));self.assertEqual(target.read_bytes(),body)
            with self.assertRaises(FileExistsError):attempt(body)


class CatalogSnapshotTests(unittest.TestCase):
    def test_verified_daily_slot_survives_invalid_source_and_wrong_mount(self):
        import recovery_snapshot
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'field';volume=Path(tmp)/'buffer';root.mkdir();volume.mkdir()
            (root/'.field-station-volume').write_text('field')
            (volume/'.field-spool-volume').write_text('buffer')
            for n in recovery_snapshot.REQUIRED:(root/n).write_text('{}')
            p=root/'retention/receipts/one.json';p.parent.mkdir(parents=True);p.write_text('{"ok":true}')
            cfg=dict(root=str(root),identity='field',snapshot_volume=str(volume),snapshot_identity='buffer')
            with patch.object(Path,'is_mount',return_value=True),patch.object(recovery_snapshot,'separate_devices',return_value=True):
                first=recovery_snapshot.snapshot(cfg,{})
                output=volume/'field-station-recovery'/first['slot'];content=output.read_bytes()
                self.assertEqual(first['entries'],3)
                self.assertEqual(recovery_snapshot.snapshot(cfg,first),first)
                with tarfile.open(output) as t:
                    checks=json.load(t.extractfile('checksums.json'))
                    self.assertEqual(checks['retention/receipts/one.json'],hashlib.sha256(p.read_bytes()).hexdigest())
                p.write_text('{')
                with self.assertRaises(ValueError):recovery_snapshot.snapshot(cfg,{})
                (volume/'.field-spool-volume').write_text('wrong')
                with self.assertRaises(OSError):recovery_snapshot.snapshot(cfg,{})
                self.assertEqual(output.read_bytes(),content)
                self.assertEqual(list(output.parent.iterdir()),[output])


class WriterSchedulingTests(unittest.TestCase):
    def test_busy_writer_queues_the_next_unit(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as tmp,ThreadPoolExecutor(max_workers=1) as executor:
            volume=Path(tmp);locks=volume/'locks';started=threading.Event()
            def write_next():
                started.set()
                with pool.writer_slot(locks,volume):return 'verified'
            with pool.writer_slot(locks,volume):
                future=executor.submit(write_next)
                self.assertTrue(started.wait(2))
                with self.assertRaises(BlockingIOError):
                    with pool.writer_slot(locks,volume,wait=False):pass
                self.assertFalse(future.done())
            self.assertEqual(future.result(timeout=2),'verified')

    def test_new_archives_prefer_an_idle_destination(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            stores=[dict(volume=v,root=str(Path(tmp)/v)) for v in ('primary','secondary')]
            @contextmanager
            def slot(directory,volume,wait):
                if volume=='primary':raise BlockingIOError
                yield
            with patch.object(pool,'available',return_value=True),patch.object(pool.shutil,'disk_usage',return_value=SimpleNamespace(free=128)),patch.object(pool,'writer_slot',side_effect=slot):
                self.assertEqual(pool.choose_store(stores,'a'*64,10,64,'locks'),stores[1])
