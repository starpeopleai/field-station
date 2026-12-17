import tempfile,unittest
from pathlib import Path
import numpy as np
from recognition_store import RecognitionStore
class StoreTests(unittest.TestCase):
 def test_idle_writer_releases_durable_background_before_next_command(self):
  import weakref
  from contextlib import closing
  from unittest.mock import patch
  from recognition_store import AsyncRecognitionStore
  snapshots=[]
  commit=RecognitionStore.commit
  def record_snapshot(store,state,background):
   snapshots.append(weakref.ref(background))
   commit(store,state,background)
  with tempfile.TemporaryDirectory() as root:
   path=Path(root)/'results.sqlite'
   pixels=np.arange(24,dtype=np.float32).reshape(4,6)
   state=dict(last_sequence=7,last_pts=7/60)
   with patch.object(RecognitionStore,'commit',record_snapshot),closing(AsyncRecognitionStore(path)) as writer:
    writer.load()
    writer.add('run',dict(sequence=7,pts_seconds=7/60,received_epoch=10,observations=[]),'model')
    self.assertEqual(writer.commit(state,pixels).result(timeout=5),state)
    writer.pending.join()
    self.assertEqual(writer.last_committed,state)
    self.assertIsNone(snapshots[0]())
   with closing(RecognitionStore(path)) as recovered:
    saved,background=recovered.load()
    self.assertEqual((saved['last_sequence'],saved['last_pts']),(7,7/60))
    np.testing.assert_array_equal(background,pixels)

 def test_checkpoint_reuses_contiguous_pixels_and_preserves_c_order(self):
  import zlib
  from unittest.mock import patch
  pixels=np.arange(24,dtype=np.float32).reshape(4,6)
  with tempfile.TemporaryDirectory() as root:
   store=RecognitionStore(Path(root)/'results.sqlite')
   try:
    for bg in (pixels,pixels.T,pixels[::-1,::2],None):
     with self.subTest(shape=None if bg is None else bg.shape):
      expected=zlib.compress(bg.tobytes() if bg is not None else b'',1)
      with patch.object(zlib,'compress',wraps=zlib.compress) as compress:
       store.commit(dict(last_sequence=17,last_pts=.25),bg)
      if bg is pixels:
       self.assertTrue(np.shares_memory(np.frombuffer(compress.call_args.args[0],dtype=np.float32),pixels))
      self.assertEqual(store.db.execute('SELECT background FROM checkpoint').fetchone()[0],expected)
      state,restored=store.load()
      self.assertEqual((state['last_sequence'],state['last_pts']),(17,.25))
      if bg is None:self.assertIsNone(restored)
      else:np.testing.assert_array_equal(restored,bg)
   finally:store.close()
 def test_queued_checkpoints_fail_promptly_and_reopen_at_last_durable_frame(self):
  import errno,threading
  from unittest.mock import patch
  from recognition_store import AsyncRecognitionStore
  with tempfile.TemporaryDirectory() as root:
   path=Path(root)/'results.sqlite';writer=AsyncRecognitionStore(path);writer.load()
   row=dict(sequence=0,pts_seconds=0,received_epoch=10,observations=[])
   writer.add('run',row,'model');writer.commit(dict(last_sequence=0),None).result(timeout=5)
   entered=threading.Event();release=threading.Event()
   def disk_full(*args):
    entered.set();release.wait(5)
    raise OSError(errno.ENOSPC,'disk full')
   with patch.object(RecognitionStore,'add',disk_full):
    writer.add('run',dict(row,sequence=1),'model')
    try:
     self.assertTrue(entered.wait(5))
     pending=[writer.commit(dict(last_sequence=1),None) for _ in range(2)]
    finally:release.set()
    for checkpoint in pending:
     with self.assertRaises(OSError) as result:checkpoint.result(timeout=5)
     self.assertEqual(result.exception.errno,errno.ENOSPC)
    with self.assertRaises(RuntimeError):writer.close()
   recovered=RecognitionStore(path)
   try:
    self.assertEqual(recovered.load()[0]['last_sequence'],0)
    self.assertEqual(recovered.db.execute('SELECT sequence FROM frames').fetchall(),[(0,)])
   finally:recovered.close()
 def test_uncommitted_frames_replay_with_exact_state(self):
  with tempfile.TemporaryDirectory() as root:
   path=Path(root)/'results.sqlite';s=RecognitionStore(path);bg=np.arange(12,dtype=np.float32).reshape(3,4)
   row=dict(sequence=0,pts_seconds=0,received_epoch=10,observations=[{'proposed_track_id':'object-1'}]);s.add('run',row,'model');s.commit(dict(last_sequence=0,tracks={'object-1':{'vx':3}}),bg)
   s.add('run',dict(row,sequence=1),'model');s.close();r=RecognitionStore(path);state,restored=r.load();self.assertEqual(state['last_sequence'],0);self.assertEqual(state['tracks']['object-1']['vx'],3);np.testing.assert_array_equal(bg,restored);self.assertEqual(r.db.execute('SELECT count(*) FROM frames').fetchone()[0],1)
   r.add('run',dict(row,sequence=1),'model');r.commit(dict(last_sequence=1),bg);r.close()
 def test_duplicate_native_frame_is_rejected(self):
  import sqlite3
  with tempfile.TemporaryDirectory() as root:
   s=RecognitionStore(Path(root)/'results.sqlite');row=dict(sequence=0,pts_seconds=0,received_epoch=10,observations=[]);s.add('run',row,'model')
   with self.assertRaises(sqlite3.IntegrityError):s.add('run',row,'model')
   s.close()
 def test_partition_recovery_preserves_all_generations_and_is_idempotent(self):
  import sqlite3
  with tempfile.TemporaryDirectory() as root:
   path=Path(root)/'results.sqlite';s=RecognitionStore(path)
   for generation in ('a','z'):
    for seq in range(3):s.add(generation,dict(sequence=seq,pts_seconds=seq,received_epoch=10,observations=[]),'model')
   s.commit(dict(last_sequence=2),None)
   folder=path.parent/'partitions';folder.mkdir();archive=sqlite3.connect(folder/'one.sqlite');s.db.backup(archive);archive.close();s.close()
   for _ in range(2):
    s=RecognitionStore(path)
    self.assertEqual(s.db.execute('SELECT count(*) FROM frames').fetchone()[0],0)
    self.assertEqual(s.db.execute('SELECT * FROM archived_ranges ORDER BY generation').fetchall(),[('a',2),('z',2)])
    self.assertEqual(s.load()[0]['last_sequence'],2);s.close()
