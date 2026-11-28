"""Verify the movement of a bright point against nearby image features."""
import math
import cv2
import numpy as np


def point(frame, box):
    x, y, w, h = map(int, box)
    if min(w,h) < 1 or max(w,h) > 96 or min(x,y) < 0:
        return None
    roi = frame[y:y+h,x:x+w]
    if roi.shape[:2] != (h,w):
        return None
    gray = roi if roi.ndim == 2 else cv2.cvtColor(roi,cv2.COLOR_RGB2GRAY)
    floor, peak = float(np.median(gray)), int(gray.max())
    if peak-floor < 12:
        return None
    mask = (gray >= floor + (peak-floor)*0.65).astype('uint8')
    count, _, stats, centers = cv2.connectedComponentsWithStats(mask)
    if count != 2 or max(stats[1,2:4]) > 20:
        return None
    return centers[1] + [x,y]


class MotionCheck:
    """Short-lived context for one appearance-positive event and one tracker ID."""
    def __init__(self, obs, pts, sequence, origin, patch, anchors):
        self.track = obs['proposed_track_id']
        self.start = self.last = pts
        self.sequence = sequence
        self.left, self.top, self.first = origin
        self.patch, self.anchors = patch, anchors
        self.steps = []

    @classmethod
    def start_check(cls, frame, obs, pts, sequence):
        if obs.get('ambiguous_link') or not obs.get('proposed_track_id'):
            return None
        first = point(frame,obs['box'])
        if first is None:
            return None
        x,y = map(round, first)
        left,top = max(0,x-112),max(0,y-112)
        patch = frame[top:y+113,left:x+113]
        patch = patch.copy() if patch.ndim == 2 else cv2.cvtColor(patch,cv2.COLOR_RGB2GRAY)
        mask = np.full_like(patch,255)
        cv2.circle(mask,(x-left,y-top),36,0,-1)
        anchors = cv2.goodFeaturesToTrack(patch,32,.035,10,mask=mask)
        if anchors is None or len(anchors)<3:
            return None
        return cls(obs,pts,sequence,(left,top,first),patch,anchors)

    def advance(self,frame,obs,pts,sequence):
        if (obs.get('proposed_track_id')!=self.track or obs.get('ambiguous_link') or
                obs.get('source_discontinuity') or sequence<=self.sequence or pts-self.last>.45):
            return 'expired'
        if pts-self.last < .12:
            return None
        self.sequence,self.last = sequence,pts
        observed = point(frame,obs['box'])
        if observed is None:
            return 'expired'
        h,w = self.patch.shape
        current=frame[self.top:self.top+h,self.left:self.left+w]
        if current.shape[:2]!=(h,w):
            return 'expired'
        if current.ndim!=2:
            current=cv2.cvtColor(current,cv2.COLOR_RGB2GRAY)
        positions,ok,err=cv2.calcOpticalFlowPyrLK(self.patch,current,self.anchors,None)
        good=(ok.ravel()!=0) & (err.ravel()<12)
        anchors=self.anchors.reshape(-1,2)[good]
        shifts=positions.reshape(-1,2)[good]-anchors
        if len(shifts)<3:
            return 'expired'
        shift=np.median(shifts,axis=0)
        agree=np.linalg.norm(shifts-shift,axis=1)<1.5
        if agree.sum()<max(3,len(self.anchors)*.65) or np.ptp(anchors[agree],axis=0).max()<32 or np.linalg.norm(shift)>3:
            return 'expired'
        delta=observed-self.first-shift
        self.steps.append(delta)
        elapsed=pts-self.start
        distance=float(np.linalg.norm(delta))
        if len(self.steps)<3 or elapsed<.45 or distance<6:
            return None
        # Progress through an intermediate position rules out a single centroid jump.
        direction=delta/distance
        if not any(.2*distance < s@direction < .8*distance for s in self.steps[:-1]):
            return None
        travel=sum(math.dist(a,b) for a,b in zip([np.zeros(2)]+self.steps,self.steps))
        if distance < .8*travel:
            return None
        return dict(method='scene-relative-point-v1',frames=1+len(self.steps),
                    elapsed_seconds=round(elapsed,3),displacement_px=round(distance,2))
