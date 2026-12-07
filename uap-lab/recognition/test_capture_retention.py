import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from capture_retention import RetentionHistory, capture_metrics
from recognition.recognition_alerts import AlertOutbox, recent_detections
from spool_events import SpoolEvents
import station_settings


class CaptureRetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / 'station-settings.json'
        self.enterContext(patch('station_location.location_at', return_value={}))
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root)))

    def toggle(self, epoch, enabled):
        with patch('station_settings.time.time', return_value=epoch):
            return station_settings.update(self.root, {'retain_anomalous_only': enabled})

    def test_activation_uses_capture_time_even_across_restarts_and_multiple_toggles(self):
        self.assertFalse(station_settings.settings(self.root)['retain_anomalous_only'])
        for epoch, enabled in [(100, True), (200, True), (300, False), (400, True)]:
            self.assertEqual(self.toggle(epoch, enabled)['retain_anomalous_only'], enabled)
        settings = json.loads(self.file.read_text())
        self.assertEqual([change['epoch'] for change in settings['anomalous_retention_changes']], [100, 300, 400])
        history = RetentionHistory(settings)
        self.assertEqual([history.enabled_at(t) for t in (99, 100, 299, 300, 399, 400)],
                         [False, True, True, False, False, True])
        with self.assertRaises(ValueError):
            self.toggle(500, 'true')
        with self.assertRaises(ValueError):
            station_settings.update(self.root, {'anomalous_retention_changes': []})
        with self.assertRaises(ValueError):
            self.toggle(390, False)
        self.assertEqual(settings, json.loads(self.file.read_text()))

    def test_ambiguous_dates_and_broken_history_keep_captures(self):
        self.toggle(100, True)
        settings = json.loads(self.file.read_text())
        history = RetentionHistory(settings)
        self.assertFalse(any(history.enabled_at(t) for t in (None, True, float('nan'))))
        for changes in (None, [], [False], [{'epoch': 100, 'enabled': False}],
                        [{'epoch': 100, 'enabled': True}, {'epoch': 50, 'enabled': True}]):
            self.assertFalse(RetentionHistory(dict(settings, anomalous_retention_changes=changes)).enabled_at(110))

    def test_outbox_keeps_old_negative_and_only_new_anomaly_in_mixed_frame(self):
        self.toggle(100, True)
        history = RetentionHistory(json.loads(self.file.read_text()))
        outbox = AlertOutbox(self.root / 'notifications' / 'outbox')
        frame = np.zeros((96, 160, 3), dtype=np.uint8)
        def submit(seq, epoch, labels):
            observations = [dict(box=[10+i*70, 10, 16, 16], suggested_label=label, model='test',
                                 scores={'anomalous': .9 if label=='anomalous' else .1},
                                 proposed_track_id=i) for i, label in enumerate(labels)]
            row = dict(received_epoch=epoch, sequence=seq, pts_seconds=seq*11,
                       observations=observations, alert_frame=frame)
            return outbox.submit('run-test', row, list(range(len(labels))), [b'']*len(labels),
                                 anomalous_only=history.enabled_at(epoch))
        with patch('air_traffic.attach'), patch('review_color.request'), \
                patch('recognition.satellite_model.appearance', return_value={'appearance_match':False}):
            self.assertEqual(submit(1, 99, ['not_anomalous']), 1)
            self.assertEqual(submit(2, 100, ['not_anomalous']), 0)
            self.assertEqual(submit(3, 101, ['not_anomalous','anomalous']), 1)
        records = [json.loads(p.read_text()) for p in outbox.root.glob('*/event.json')]
        self.assertEqual(sorted((e['sequence'], e['classification']) for e in records),
                         [(1,'not_anomalous'), (3,'anomalous')])
        self.assertEqual(len(list(outbox.root.glob('*/native-object.png'))), 2)
        rows, _ = recent_detections(outbox.root, 0)
        self.assertEqual({r['id'] for r in rows}, {e['id'] for e in records})

    def test_provisional_video_requires_anomalous_trigger_and_preserves_postroll(self):
        run = self.root / 'run-test'
        run.mkdir()
        events = SpoolEvents(self.root)
        raw = [[1,2,3,4], [20,30,4,5]]
        metrics = {'global_change':True, 'candidate_count':2}
        observations = [{'box': raw[0], 'suggested_label':'not_anomalous'}, {'box':raw[1]}]
        def update(seq):
            info = capture_metrics(metrics, observations, True)
            events.update(dict(sequence=seq, pts_seconds=seq, received_epoch=100+seq),
                          raw, info, run.name, 'model')
        update(1)
        self.assertIsNone(events.event)
        observations[1]['suggested_label'] = 'anomalous'
        update(2)
        sid = events.event['session_id']
        observations[1]['suggested_label'] = 'not_anomalous'
        update(12)
        self.assertIsNone(events.event)
        saved = json.loads((run/'events'/(sid+'.json')).read_text())
        self.assertEqual(saved['end_pts'], 12)
        candidates = (run/'candidates'/(sid+'.jsonl')).read_text().splitlines()
        self.assertEqual([json.loads(r)['boxes'] for r in candidates], [[raw[1]]])
        self.assertIs(capture_metrics(metrics, observations, False), metrics)

    def test_older_open_video_keeps_its_original_motion_window(self):
        run = self.root/'run-test'
        run.mkdir()
        events = SpoolEvents(self.root)
        def motion(pts, enabled):
            metrics = capture_metrics({'global_change': True}, [], enabled)
            events.update(dict(sequence=pts, pts_seconds=pts, received_epoch=100+pts),
                          [], metrics, run.name, 'model')
        motion(1, False)
        sid = events.event['session_id']
        motion(6, True)
        self.assertEqual(events.event['end_pts'], 16)
        motion(16, True)
        self.assertIsNone(events.event)
        self.assertTrue((run/'events'/(sid+'.json')).exists())
