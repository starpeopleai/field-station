import unittest
import numpy as np
from satellite_motion import MotionCheck


class MotionTests(unittest.TestCase):
    def walk(self,offsets,camera=False,blink=False,track_switch=False):
        rng=np.random.default_rng(42)
        base=np.repeat(rng.integers(0,40,(256,256,1),dtype=np.uint8),3,axis=2)
        check=None
        for i,offset in enumerate(offsets):
            scene=np.roll(base,offset,axis=1) if camera else base.copy()
            x=110+offset
            scene[110:113,x:x+3]=160+(i%2)*90 if blink else 240
            jitter=(i%3)-1
            obs=dict(box=[x-5+jitter,105,14,14],proposed_track_id='b' if track_switch and i else 'a')
            if i==0:
                check=MotionCheck.start_check(scene,obs,0,0)
                self.assertIsNotNone(check)
            else:
                outcome=check.advance(scene,obs,i*.16,i)
                if outcome:return outcome
        return None

    def test_stationary_light_flickering_and_jittering_box(self):
        self.assertIsNone(self.walk([0]*8,blink=True))

    def test_consistent_motion(self):
        r=self.walk([0,2,4,6,8])
        self.assertGreaterEqual(r['frames'],4)
        self.assertGreaterEqual(r['displacement_px'],6)

    def test_camera_motion_track_switch_and_one_off_jump(self):
        self.assertEqual(self.walk([0,2,4,6,8],camera=True),'expired')
        self.assertEqual(self.walk([0,2,4,6],track_switch=True),'expired')
        self.assertIsNone(self.walk([0,0,12,12,12]))
