import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import alert_evidence


class AlertWindowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.root/'capture-spool/run-abc'
        self.run.mkdir(parents=True)
        self.index = self.run/'segments-index.jsonl'

    def alert(self, key, pts):
        folder = self.root/'notifications/outbox'/f'{key:032x}'
        folder.mkdir(parents=True)
        (folder/'event.json').write_text(json.dumps(dict(generation=self.run.name, pts_seconds=pts)))
        return folder/'review-source.json'

    def segment(self, number, start, end):
        name = f'segment-{number:09d}.mkv'
        data = name.encode()
        (self.run/name).write_bytes(data)
        entry = dict(file=name, start=start, end=end, bytes=len(data),
                     sha256=hashlib.sha256(data).hexdigest())
        with self.index.open('a') as stream:
            print(json.dumps(entry), file=stream)
        return entry

    def test_inclusive_ties_and_index_order_after_post_roll_arrives(self):
        receipt = self.alert(1, 10.25)
        self.segment(0, 0, 5.24)
        expected = [self.segment(1, 4, 5.25), self.segment(2, 5, 5.25),
                    self.segment(3, 5.25, 15.24)]
        self.assertEqual(alert_evidence.preserve(self.root),
                         dict(protected_alerts=0, linked_segments=0, errors=[]))
        self.assertFalse(receipt.exists())
        expected.extend([self.segment(4, 15.25, 16), self.segment(5, 15.25, 17)])
        self.segment(6, 15.26, 18)
        self.assertEqual(alert_evidence.preserve(self.root),
                         dict(protected_alerts=1, linked_segments=5, errors=[]))
        self.assertEqual(json.loads(receipt.read_text())['segments'], expected)

    def test_out_of_order_starts_or_ends_keep_original_order(self):
        cases = ([(6, 8), (16, 17), (14, 18)], [(1, 6), (2, 4), (3, 16)])
        for key, times in enumerate(cases):
            with self.subTest(times=times):
                self.index.write_text('')
                rows = [self.segment(i, *pair) for i, pair in enumerate(times, start=3*key)]
                receipt = self.alert(key, 10)
                self.assertEqual(alert_evidence.preserve(self.root)['errors'], [])
                self.assertEqual(json.loads(receipt.read_text())['segments'], [rows[0], rows[2]])

    def test_invalid_timing_cannot_be_skipped_by_search(self):
        receipt = self.alert(1, 10)
        self.segment(0, 0, 16)
        with self.index.open('a') as stream:
            print(json.dumps(dict(start=20)), file=stream)
        result = alert_evidence.preserve(self.root)
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual(result['linked_segments'], 0)
        self.assertFalse(receipt.exists())

    def test_pending_alerts_do_not_rescan_the_generation(self):
        count = 1024
        self.index.write_text(''.join(json.dumps(dict(start=i, end=i+1))+'\n' for i in range(count)))
        for key in range(16):
            self.alert(key, count - key/10)
        reads = 0

        class Segment(dict):
            def __getitem__(self, key):
                nonlocal reads
                reads += 1
                return super().__getitem__(key)

        loads = json.loads
        with patch.object(alert_evidence.json, 'loads', lambda line: loads(
                line, object_hook=lambda row: Segment(row) if 'end' in row else row)):
            result = alert_evidence.preserve(self.root)
        self.assertEqual(result, dict(protected_alerts=0, linked_segments=0, errors=[]))
        # Allow a full order check and boundary searches, even while waiting for post-roll.
        self.assertLess(reads, 4*count)
