import sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from recognition_store import RecognitionStore, _generation_ends
from recognition_history import History

class PartitionTests(unittest.TestCase):
    def test_generation_ends_do_not_scan_frame_history(self):
        with tempfile.TemporaryDirectory() as d, closing(RecognitionStore(Path(d)/'results.sqlite')) as store:
            db=store.db
            self.assertEqual(_generation_ends(db),[])
            db.executemany('INSERT INTO frames(generation,sequence) VALUES(?,?)',
                           (('run-a',n) for n in range(4096)))
            db.execute("INSERT INTO frames(generation,sequence) VALUES('run-b',0)")
            # A full scan needs at least one SQLite instruction per row.
            db.set_progress_handler(lambda: 1, 2000)
            try:
                self.assertEqual(_generation_ends(db),[('run-a',4095),('run-b',0)])
            finally:
                db.set_progress_handler(None,0)

    def test_null_generation_cannot_hide_named_generations_during_rollover(self):
        with tempfile.TemporaryDirectory() as d, closing(RecognitionStore(Path(d)/'results.sqlite')) as store:
            store.partition_bytes=1
            for gen,n in [(None,3),('run-a',7)]:
                store.add(gen,dict(sequence=n,pts_seconds=n/60,received_epoch=100+n/60,observations=[]),'model')
            store.commit(dict(last_sequence=7),None)
            self.assertEqual(list(store.db.execute('SELECT * FROM archived_ranges ORDER BY generation')),
                             [(None,3),('run-a',7)])
            self.assertEqual(list(store.db.execute('SELECT generation,sequence FROM frames')),[(None,3)])

    def test_rollover_preserves_each_generation_and_its_exact_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'results.sqlite'
            with closing(RecognitionStore(path)) as store:
                store.partition_bytes=1
                store.rotate()
                self.assertFalse((path.parent/'partitions').exists())
                for gen,n in [('run-b',0),('run-a',9),('run-aa',42),('run-a',4)]:
                    store.add(gen,dict(sequence=n,pts_seconds=n/60,received_epoch=100+n/60,
                                       observations=[dict(box=[1,2,3,4])]),'model')
                query='SELECT * FROM frames ORDER BY generation,sequence'
                expected=list(store.db.execute(query))
                store.commit(dict(generation='run-a',last_sequence=9),None)
                ends=[('run-a',9),('run-aa',42),('run-b',0)]
                self.assertEqual(list(store.db.execute('SELECT * FROM archived_ranges ORDER BY generation')),ends)
                self.assertEqual(list(store.db.execute(query)),[])
            archive=next((path.parent/'partitions').glob('*.sqlite'))
            with closing(sqlite3.connect(archive)) as db:
                self.assertEqual(list(db.execute(query)),expected)
            with closing(RecognitionStore(path)) as store:
                for gen,last in ends:
                    row=dict(sequence=last,pts_seconds=last/60,received_epoch=100+last/60,observations=[])
                    with self.assertRaises(sqlite3.IntegrityError):
                        store.add(gen,row,'model')
                    store.add(gen,dict(row,sequence=last+1,pts_seconds=(last+1)/60),'model')

    def test_rollover_keeps_checkpoint_history_and_duplicate_guard(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'results.sqlite';store=RecognitionStore(path);store.partition_bytes=1
            for n in range(3):
                store.add('run',dict(sequence=n,pts_seconds=n,received_epoch=n,observations=[]),'model')
                store.commit(dict(last_sequence=n),None)
            self.assertEqual(store.db.execute('SELECT count(*) FROM frames').fetchone()[0],0)
            store.close();store=RecognitionStore(path)
            self.assertEqual(store.load()[0]['last_sequence'],2)
            with closing(History(path)) as history:
                self.assertIsNone(history.pts_bounds('absent'))
                self.assertEqual(history.pts_bounds('run'),(0.,2.))
                rows=list(history.execute('SELECT sequence,model,observations FROM frames WHERE generation=? AND sequence BETWEEN ? AND ? ORDER BY sequence',('run',0,2)))
                self.assertEqual([r[0] for r in rows],[0,1,2])
                self.assertEqual(history.execute('SELECT pts FROM frames WHERE generation=? ORDER BY pts DESC LIMIT 1',('run',)).fetchone(),(2.0,))
            with self.assertRaises(sqlite3.IntegrityError):store.add('run',dict(sequence=1,pts_seconds=1,received_epoch=1,observations=[]),'model')
            store.close()
    def test_published_snapshot_before_prune_recovers_without_duplicate_results(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'results.sqlite';store=RecognitionStore(path)
            store.add('run',dict(sequence=0,pts_seconds=0,received_epoch=0,observations=[]),'model');store.commit(dict(last_sequence=0),None)
            folder=path.parent/'partitions';folder.mkdir();db=sqlite3.connect(folder/'1.sqlite');store.db.backup(db);db.close()
            with closing(History(path)) as history:
                self.assertEqual(history.pts_bounds('run'),(0.,0.))
                self.assertEqual(len(list(history.execute('SELECT sequence,model,observations FROM frames WHERE generation=? ORDER BY sequence',('run',)))),1)
            store.close();store=RecognitionStore(path)
            self.assertEqual(store.db.execute('SELECT count(*) FROM frames').fetchone()[0],0);self.assertEqual(store.load()[0]['last_sequence'],0);store.close()
    def test_rollover_does_not_copy_free_pages(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'results.sqlite';store=RecognitionStore(path)
            store.db.execute('PRAGMA auto_vacuum=NONE');store.db.execute('VACUUM')
            store.db.execute('CREATE TABLE discarded(payload BLOB)')
            store.db.execute('INSERT INTO discarded VALUES(zeroblob(8388608))');store.db.commit()
            store.db.execute('DELETE FROM discarded');store.db.commit()
            self.assertGreater(store.db.execute('PRAGMA freelist_count').fetchone()[0],1000)
            store.partition_bytes=1
            store.add('run',dict(sequence=1,pts_seconds=1,received_epoch=1,observations=[{'label':'anomalous'}]),'model')
            store.commit(dict(last_sequence=1),None)
            archive=next((path.parent/'partitions').glob('*.sqlite'))
            self.assertLess(archive.stat().st_size,1024*1024)
            with closing(sqlite3.connect(archive)) as db:
                self.assertEqual(db.execute('PRAGMA freelist_count').fetchone(),(0,))
                self.assertEqual(db.execute('SELECT count(*) FROM frames').fetchone(),(1,))
                self.assertEqual(db.execute('PRAGMA quick_check').fetchone(),('ok',))
            store.close()
if __name__=='__main__':unittest.main()
