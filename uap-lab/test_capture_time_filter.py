import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from capture_time_filter import filter_objects


class CaptureTimeFilterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        path = self.data / 'observation-metrics/capture-times-v3.sqlite3'
        path.parent.mkdir()
        self.db = self.enterContext(closing(sqlite3.connect(path)))
        self.db.execute('CREATE TABLE events(id TEXT PRIMARY KEY, captured REAL, pts REAL, prediction TEXT)')
        with self.db:
            self.db.executemany('INSERT INTO events VALUES (?, ?, 2, NULL)',
                                ((str(i), 100 + i) for i in range(5000)))

    def test_sparse_lookup_reads_only_needed_events_and_preserves_order(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        rows = [dict(id=str(i)) for i in reversed(range(501))]
        rows.insert(1, dict(id='900', detected_epoch=125.5))
        rows.append(dict(id='sample', video_id='1', sample_id='other'))
        records = [dict(event_id='1', sample_id='other', pts_seconds=2.25)]
        fetched = []
        connect = sqlite3.connect

        def instrument(*args, **kwargs):
            db = connect(*args, **kwargs)

            def record(cursor, row):
                if cursor.description[0][0] == 'id':
                    fetched.append(row[0])
                    if len(fetched) == 1:
                        # A concurrent refresh must not affect later batches.
                        with self.db:
                            self.db.execute('UPDATE events SET captured=captured+1000')
                return row

            db.row_factory = record
            return db

        with patch('capture_time_filter.sqlite3.connect', side_effect=instrument):
            result = filter_objects(self.data, rows, records, 100, 600)
        expected = list(reversed(range(100, 601)))
        expected.insert(1, 125.5)
        expected.append(101.25)
        self.assertEqual(result, [dict(row, captured_epoch=t) for row, t in zip(rows, expected)])
        self.assertEqual(len(fetched), 501)
        self.assertEqual(set(fetched), {str(i) for i in range(501)})
        self.assertEqual(filter_objects(self.data, rows, records, 100, 600),
                         [dict(rows[1], captured_epoch=125.5)])

    def test_review_offsets_fallbacks_and_through_second(self):
        with self.db:
            self.db.execute("UPDATE events SET captured=NULL WHERE id='2'")
        rows = [dict(id='1', detected_epoch=100), dict(id='2'), dict(id='missing'),
                dict(id='3', detected_epoch=0), dict(id='4'), dict(id='5', captured_epoch=100)]
        records = [dict(event_id='1', pts_seconds=2.75),
                   dict(event_id='2', pts_seconds=3, pre_review_models=dict(captured_epoch=100)),
                   dict(event_id='missing', captured_epoch=100.5),
                   dict(event_id='3', pts_seconds=-1), dict(event_id='4', pts_seconds=-1)]
        result = filter_objects(self.data, iter(rows), records, 100, 100)
        self.assertEqual(result, [dict(row, captured_epoch=t)
                                  for row, t in zip(rows, [100.75, 100, 100.5, 100])])
        with self.db:
            self.db.execute("UPDATE events SET pts=1 WHERE id='1'")
        self.assertEqual(filter_objects(self.data, rows, records, 100, 100), result[1:])

    def test_dense_history_keeps_all_matches(self):
        rows = [dict(id=str(i)) for i in range(5000)]
        self.assertEqual(filter_objects(self.data, rows, [], 5098, None),
                         [dict(id='4998', captured_epoch=5098), dict(id='4999', captured_epoch=5099)])

    def test_unreviewed_fallback_and_changed_review(self):
        rows = [dict(id='missing', captured_epoch=0), dict(id='1')]
        self.assertEqual(filter_objects(self.data, rows, [], 0, 101),
                         [rows[0], dict(id='1', captured_epoch=101)])
        records = [dict(event_id='missing', captured_epoch=42), dict(event_id='1', pts_seconds=3)]
        self.assertEqual(filter_objects(self.data, rows, records, 0, 101),
                         [dict(id='missing', captured_epoch=42)])

    def assert_scans(self, rows, start, end, expected):
        connect = sqlite3.connect
        statements = []

        def instrument(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with patch('capture_time_filter.sqlite3.connect', side_effect=instrument):
            result = filter_objects(self.data, rows, [], start, end)
        self.assertEqual(result, expected)
        self.assertFalse(any(' IN (' in sql.upper() for sql in statements))

    def test_legacy_queue_scans_when_most_history_has_no_timestamp(self):
        rows = [dict(id=str(i)) for i in range(250, 750)]
        for timed in (1250, 500):
            with self.subTest(timed=timed):
                with self.db:
                    self.db.execute('UPDATE events SET captured=NULL WHERE rowid>?', (timed,))
                self.assert_scans(rows, 598, 600, [dict(id=str(i), captured_epoch=100+i)
                                                   for i in range(498, min(timed, 501))])

    def test_legacy_queue_scans_for_aligned_and_shifted_timestamp_blocks(self):
        # 16 periods. Sampling only the first 32 rows of each misses every gap.
        with self.db:
            self.db.executemany('INSERT INTO events(id) VALUES (?)', ((str(i),) for i in range(5000, 20000)))
        rows = [dict(id=str(i)) for i in reversed(range(2000))]
        for shift in (0, 125):
            with self.subTest(shift=shift):
                with self.db:
                    self.db.execute('''UPDATE events SET captured=CASE
                        WHEN (rowid-1)%1250 BETWEEN ? AND ? THEN rowid+99 END''', (shift, shift+124))
                expected = [dict(id=str(i), captured_epoch=100+i) for i in reversed(range(2000))
                            if shift <= i%1250 < shift+125]
                self.assert_scans(rows, 100, 2099, expected)
