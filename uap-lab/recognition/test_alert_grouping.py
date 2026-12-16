import json
import os
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from recognition_alerts import AlertOutbox, render_screenshot


def repeated_detections(count):
    """Already notified objects in shuffled order, with small shifts each frame."""
    rng = random.Random(731)
    groups = [dict(generation='run-test', id=f'{i:032x}', notified=True,
                   classification='not_anomalous' if i % 8 else 'anomalous',
                   cx=60 + 120 * (i % 16), cy=65 + 130 * (i // 16),
                   first=0, last=0, hits=1, sequence=0) for i in range(count)]
    frames = []
    for seq in range(1, 121):
        observations = [
            dict(box=[g['cx'] - 8 + rng.randint(-4, 4), g['cy'] - 8 + rng.randint(-4, 4), 16, 16],
                 suggested_label=g['classification'], proposed_track_id=i)
            for i, g in enumerate(groups)]
        rng.shuffle(observations)
        pts = seq * 1001 / 60000
        frames.append(dict(sequence=seq, pts_seconds=pts, received_epoch=1000 + pts,
                           observations=observations))
    return groups, frames


class AlertGroupingTests(unittest.TestCase):
    def test_simultaneous_alerts_share_one_encoding_only_within_a_frame(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=str(root)))
        self.enterContext(patch('air_traffic.attach'))
        self.enterContext(patch('review_color.request'))
        box = AlertOutbox(root / 'notifications' / 'outbox')
        frame = np.zeros((96, 160, 3), dtype=np.uint8)
        observations = [
            dict(box=[0, 0, 16, 12], suggested_label='anomalous', model='v',
                 scores={'anomalous': .9}, proposed_track_id='left'),
            dict(box=[144, 84, 16, 12], suggested_label='not_anomalous', model='v',
                 scores={'anomalous': .1}, proposed_track_id='right')]
        save = Image.Image.save
        for seq in (1, 2):
            # Reuse the array after both groups expire. No previous pixels may leak.
            frame[:] = [10, 20, seq * 50]
            frame[:12, :16] = 200
            row = dict(sequence=seq, pts_seconds=11 * seq, received_epoch=100 + 11 * seq,
                       alert_frame=frame, observations=observations)
            with patch.object(Image.Image, 'save', autospec=True, side_effect=save) as saves:
                self.assertEqual(box.submit('run-test', row, [0, 1], [b'', b'']), 2)
            # One clean full frame and two individually marked full frames.
            self.assertEqual(sum(call.args[0].size == (160, 96) for call in saves.call_args_list), 3)
            folders = [box.root / group['id'] for group in box.groups]
            self.assertFalse((folders[0] / 'source-frame.png').samefile(folders[1] / 'source-frame.png'))
            for folder, obs in zip(folders, observations, strict=True):
                event = json.loads((folder / 'event.json').read_text())
                self.assertEqual(event['track'], obs['proposed_track_id'])
                self.assertEqual(event['classification'], obs['suggested_label'])
                self.assertEqual(event['pts_seconds'], row['pts_seconds'])
                self.assertEqual(event['detected_epoch'], row['received_epoch'])
                bounds = render_screenshot(frame, obs['box'], root / 'object.png')
                self.assertEqual(event['bounds'], bounds)
                for name in ('source-frame.png', 'object.png', 'native-object.png', 'object-detail.png'):
                    self.assertEqual((folder / name).read_bytes(), (root / name).read_bytes(), name)
            restarted = AlertOutbox(box.root)
            self.assertEqual(restarted.submit('run-test', row, [0, 1], [b'', b'']), 0)

    def test_shuffled_repeats_preserve_group_order_and_restart_state(self):
        for count in (4, 32, 128):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as root:
                groups, frames = repeated_detections(count)
                box = AlertOutbox(root)
                box.groups = [g.copy() for g in groups]
                indices, crops = list(range(count)), [b''] * count
                for row in frames:
                    self.assertEqual(box.submit('run-test', row, indices, crops), 0)
                    for obs in row['observations']:
                        g = groups[obs['proposed_track_id']]
                        x, y, w, h = obs['box']
                        g.update(cx=x + w/2, cy=y + h/2, last=row['pts_seconds'],
                                 sequence=row['sequence'], hits=g['hits'] + 1)
                    self.assertEqual(box.groups, groups)
                box.persist(force=True)
                restored = AlertOutbox(root)
                self.assertEqual(restored.groups, groups)
                self.assertEqual(restored.watermark, dict(generation='run-test', sequence=120))
                self.assertEqual(restored.submit('run-test', row, indices, crops), 0)
                self.assertEqual(restored.groups, groups)

    def test_radius_ties_labels_and_one_use_per_frame(self):
        def group(x, y=100):
            return dict(generation='run-test', cx=x, cy=y, first=0, last=0,
                        hits=1, sequence=0, notified=True)

        def observation(cx, width=16):
            return dict(box=[cx - width//2, 92, width, 16], suggested_label='anomalous')

        with tempfile.TemporaryDirectory() as root:
            box = AlertOutbox(root)
            # Legacy groups default to anomalous. The right-hand group wins
            # the tie by insertion order, then cannot win a second time.
            box.groups = [group(164), group(36), dict(group(100), classification='not_anomalous'),
                          group(300), group(801), group(1040, 160)]
            box.groups.extend(group(1400 + i*10) for i in range(16))
            original_count = len(box.groups)
            box.groups.append(dict(group(100), last=-0.001))  # Just expired.

            row = dict(sequence=1, pts_seconds=10, received_epoch=100, observations=[
                observation(100), observation(101), observation(101),
                observation(400, 50), observation(700, 50), observation(1000)])
            self.assertEqual(box.submit('run-test', row, range(6), [b''] * 6), 0)
            self.assertEqual([g['hits'] for g in box.groups[:6]], [2, 1, 1, 2, 1, 1])
            self.assertEqual([g['cx'] for g in box.groups[original_count:]], [101, 101, 700, 1000])
            self.assertEqual(box.groups[0]['cx'], 100)
            self.assertEqual(box.groups[3]['cx'], 400)
