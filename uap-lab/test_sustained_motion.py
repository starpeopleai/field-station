import json
import tempfile
import unittest
from pathlib import Path
from sustained_motion import SustainedMotion

class SustainedRecordingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.recorder=SustainedMotion(self.root)

    def frame(self,t,x=None,positive=False):
        objects=[] if x is None else [dict(box=[x,10,3,3],suggested_label='anomalous' if positive else 'not_anomalous')]
        self.recorder.update('run-1',dict(pts_seconds=t,received_epoch=1000+t,sequence=int(10*t),observations=objects),'v1')

    def associations(self,t,centers,label):
        objects=[dict(box=[x-2,y-2,4,4],suggested_label=label) for x,y in centers]
        self.recorder.update('run-1',dict(pts_seconds=t,received_epoch=1000+t,sequence=int(10*t),observations=objects),'v1')
        return [(track['x'],track['y'],track['seen']) for track in self.recorder.tracks]

    def test_nearest_match_keeps_input_order_on_ties_and_consumes_once(self):
        self.associations(0,[(100,100),(110,100),(300,100)],'anomalous')
        tracks=self.associations(1,[(105,100),(95,100),(301,125),(310,100)],'unknown')
        self.assertEqual(tracks,[(105,100,1),(95,100,1),(310,100,1)])

    def test_distance_limit_is_inclusive_and_unmatched_observations_seed_in_order(self):
        self.associations(0,[(100,100),(300,100),(500,100)],'anomalous')
        # At one second the radius is 57. A small horizontal offset alone
        # does not qualify a point outside the circle.
        tracks=self.associations(1,[(558,100),(301,157),(43,100)],'anomalous')
        self.assertEqual(tracks,[(43,100,1),(300,100,0),(500,100,0),(558,100,1),(301,157,1)])

    def test_two_second_gap_caps_match_radius_at_one_hundred(self):
        self.associations(0,[(150,100),(500,100)],'anomalous')
        tracks=self.associations(2,[(210,180),(601,100)],'not_anomalous')
        self.assertEqual(tracks,[(210,180,2),(500,100,0)])

    def test_dense_frame_preserves_ties_priority_radius_and_seed_order(self):
        centers = [(110,100),(100,100),(300,100),(500,100),(700,100),(4,100),(900,100),(1100,100)]
        self.associations(0, centers, 'anomalous')
        # Qualified track 1 gets first choice between two equidistant points.
        self.recorder.tracks[1]['qualified'] = True
        # Predicted x + 57 rounds below 30, but 30 - predicted x is exactly 57.
        self.recorder.tracks[5]['vx'] = -31.000000000000004
        points = [(105,100),(95,100),(243,100),(557,100),(701,157),(30,100)]
        extra = [(1800-i*10,500) for i in range(64)]
        tracks = self.associations(1, points+extra, 'anomalous')
        self.assertEqual(tracks[:8], [(95,100,1),(105,100,1),(243,100,1),(557,100,1),
                                      (700,100,0),(30,100,1),(900,100,0),(1100,100,0)])
        self.assertEqual(tracks[8:], [(701,157,1)]+[(x,y,1) for x,y in extra[:55]])

    def test_dense_matches_survive_checkpoint_and_replay(self):
        def positions(t):
            return [(1500-i*150+10*(t-20),100) for i in range(8)]

        noise = [(30*i+10,800) for i in range(32)]
        self.associations(20, positions(20), 'anomalous')
        for t in (21,22):
            self.associations(t, noise+positions(t), 'not_anomalous')
        checkpoint = self.recorder.tracks
        self.recorder = SustainedMotion(self.root)
        self.associations(22, noise, 'unknown')
        self.assertEqual(self.recorder.tracks, checkpoint)
        tracks = self.associations(23, noise+positions(23), 'unknown')
        self.assertEqual(tracks, [(x,y,23) for x,y in positions(23)])
        self.frame(33)
        path, = (self.root/'run-1/events').glob('*.json')
        event = json.loads(path.read_text())
        self.assertEqual((event['first_sequence'], event['frame_epoch'], event['onset_pts'],
                          event['start_pts'], event['last_seen_pts'], event['end_pts']),
                         (200,1020,20,10,23,33))

    def test_continuous_pass_survives_restart_and_blink(self):
        for t in range(20,150):
            if t==68:self.recorder=SustainedMotion(self.root)
            self.frame(t,None if 80<=t<83 else 5*t,t==20)
        self.frame(159)
        events=list((self.root/'run-1/events').glob('*.json'))
        self.assertEqual(len(events),1)
        record=json.loads(events[0].read_text())
        self.assertEqual((record['start_pts'],record['end_pts']),(10,159))
        self.assertFalse((self.root/'run-1/open-sustained.json').exists())

    def test_fixed_light_and_negative_motion_do_not_record(self):
        for t in range(60):self.frame(t,10+t%2,True)
        for t in range(60,120):self.frame(t,200+5*t)
        self.assertIsNone(self.recorder.event)

    def test_export_retains_one_complete_session_and_links_review_to_it(self):
        from unittest.mock import patch
        from sustained_motion import playback_url
        from spool_export import export_event
        import lab
        run=self.root/'run-1'
        for t in range(20,116):self.frame(t,3*t,t==20)
        self.frame(126)
        segments=[]
        for t in range(130):
            name=f'segment-{t:09}.mkv'
            (run/name).write_bytes(b'original')
            segments.append(dict(file=name,start=t,end=t+1,bytes=8))
        (run/'segments-index.jsonl').write_text(''.join(json.dumps(s)+'\n' for s in segments))
        path,=(run/'events').glob('*.json')
        e=json.loads(path.read_text())
        station=self.root/'station'
        (station/'sessions').mkdir(parents=True)
        with patch.object(lab,'STATION',station),patch.object(lab,'DATA',self.root):
            export_event(self.root,path)
        folder=station/'sessions'/e['session_id']
        manifest=json.loads((folder/'manifest.json').read_text())
        self.assertEqual(manifest['capture_origin'],'sustained_motion')
        self.assertFalse(manifest['window_limited'])
        self.assertEqual(manifest['elapsed_seconds'],115)
        self.assertEqual(len(list((folder/'buffer-segments').glob('*.mkv'))),115)
        (folder/'video.mp4').touch()
        url=playback_url(self.root,station,dict(generation='run-1',pts_seconds=115))
        self.assertIn(e['session_id'],url)
