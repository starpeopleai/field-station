import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
from boxed_frames import sync_boxed

class BoxedFrameTests(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.data=Path(self.tmp.name)
        self.sid='20261027T010933Z-824761';self.folder=self.data/self.sid;self.folder.mkdir()
        self.name='motion-0123456789abcdef-boxed.jpg';self.source=self.folder/self.name
        self.source.write_bytes(b'original boxed image')
        self.destination=self.data/'boxed-frames'/(self.sid+'--'+self.name)
    def tearDown(self):self.tmp.cleanup()
    def test_backfill_and_updated_annotation_are_independent_copies(self):
        self.assertEqual(sync_boxed(self.data),1)
        self.assertEqual(self.destination.read_bytes(),self.source.read_bytes())
        self.assertNotEqual(self.destination.stat().st_ino,self.source.stat().st_ino)
        self.assertEqual(sync_boxed(self.data),0)
        previous=self.source.stat().st_mtime_ns
        self.source.write_bytes(b'corrected boxed image');os.utime(self.source,ns=(previous+10**9,previous+10**9))
        self.assertEqual(sync_boxed(self.data),1);self.assertEqual(self.destination.read_bytes(),b'corrected boxed image')
        self.source.unlink();sync_boxed(self.data)
        self.assertTrue(self.destination.exists())
    def test_session_prefix_prevents_name_collisions(self):
        other=self.data/'20261027T020933Z-123456';other.mkdir();(other/self.name).write_bytes(b'another event')
        self.assertEqual(sync_boxed(self.data),2)
        self.assertEqual(len(list((self.data/'boxed-frames').glob('*.jpg'))),2)
    def test_reclassification_only_checks_old_labels_for_removal(self):
        sync_boxed(self.data)
        classified=self.destination.parent/'classified'
        key=self.destination.name
        old={classified/'objects/unknown'/key,classified/'shapes/unreviewed'/key}
        current={classified/'objects/bird'/key,classified/'shapes/round'/key}
        unrelated=classified/'objects/drone'/key
        unrelated.write_bytes(b'unindexed')
        region=dict(object=dict(label='bird'),shape=dict(label='round'))
        event=dict(id='0123456789abcdef',classification=dict(state='completed',regions=[region]))
        (self.folder/'motion-events.json').write_text(json.dumps([event]))
        checked=set()
        exists=Path.exists
        def track_exists(path):
            if path.name==key and classified in path.parents:checked.add(path)
            return exists(path)
        with patch.object(Path,'exists',track_exists):
            sync_boxed(self.data)
        self.assertLessEqual(checked,old|current)
        for path in old:self.assertFalse(path.exists())
        self.assertEqual(unrelated.read_bytes(),b'unindexed')
        for path in current:
            self.assertEqual(path.read_bytes(),self.source.read_bytes())
            self.assertEqual(path.stat().st_mtime_ns,self.source.stat().st_mtime_ns)
    def prepare_scalar_label_correction(self):
        target=self.destination.parent
        target.mkdir()
        self.source.replace(self.destination)
        index=target/'classification-index.json'
        index.write_text(json.dumps({self.destination.name:dict(objects='bird',shapes='round')}))
        sync_boxed(self.data)
        old=[target/'classified'/label/self.destination.name for label in ('objects/bird','shapes/round')]
        for path in old:self.assertEqual(path.read_bytes(),self.destination.read_bytes())
        region=dict(object=dict(label='airplane'),shape=dict(label='elongated'))
        event=dict(id='0123456789abcdef',classification=dict(state='completed',regions=[region]))
        (self.folder/'motion-events.json').write_text(json.dumps([event]))
        return index,old
    def test_scalar_labels_are_removed_after_correction_and_resync(self):
        index,old=self.prepare_scalar_label_correction()
        for _ in range(2):
            sync_boxed(self.data)
            for path in old:self.assertFalse(path.exists())
            for label in ('objects/airplane','shapes/elongated'):
                path=index.parent/'classified'/label/self.destination.name
                self.assertEqual(path.read_bytes(),self.destination.read_bytes())
            self.assertEqual(json.loads(index.read_text())[self.destination.name],
                             dict(objects=['airplane'],shapes=['elongated']))
    def test_obsolete_scalar_label_symlink_blocks_index_replacement(self):
        index,old=self.prepare_scalar_label_correction()
        previous=index.read_bytes()
        outside=self.data/'outside'
        outside.write_bytes(b'untouched')
        for path in old:
            with self.subTest(label=path.parent.name):
                path.unlink()
                path.symlink_to(outside)
                with self.assertRaisesRegex(ValueError,'Classification image must not be a symlink'):
                    sync_boxed(self.data)
                self.assertEqual(index.read_bytes(),previous)
                self.assertTrue(path.is_symlink())
                self.assertEqual(outside.read_bytes(),b'untouched')
                path.unlink()
    def test_invalid_prior_entry_blocks_index_replacement(self):
        index,_=self.prepare_scalar_label_correction()
        for entry in ('bird',dict(objects=42,shapes=['round'])):
            with self.subTest(entry=entry):
                previous=json.dumps({self.destination.name:entry})
                index.write_text(previous)
                with self.assertRaisesRegex(ValueError,'Invalid classification'):
                    sync_boxed(self.data)
                self.assertEqual(index.read_text(),previous)
    def test_null_index_entry_can_be_rebuilt_after_source_cleanup(self):
        sync_boxed(self.data)
        self.source.unlink()
        index=self.destination.parent/'classification-index.json'
        index.write_text(json.dumps({self.destination.name:None}))
        copy=self.destination.parent/'classified/objects/unknown'/self.destination.name
        copy.unlink()
        sync_boxed(self.data)
        self.assertEqual(copy.read_bytes(),self.destination.read_bytes())
        self.assertEqual(json.loads(index.read_text())[self.destination.name],
                         dict(objects=['unknown'],shapes=['unreviewed']))
    def test_symlink_destination_is_rejected_without_touching_target(self):
        other=self.data/'outside';other.mkdir();(self.data/'boxed-frames').symlink_to(other,target_is_directory=True)
        with self.assertRaises(ValueError):sync_boxed(self.data)
        self.assertEqual(list(other.iterdir()),[])
