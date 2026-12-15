import random
import tempfile
import unittest

from recognition_alerts import AlertOutbox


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
