"""Native-resolution, every-frame candidate detector. Candidates are not anomalies."""
import cv2
import numpy as np


# A second pair of blurs adds overhead. Require a substantial pixel saving.
_MIN_SPLIT_SAVINGS = 128 * 1024


def _padded_region(changed, left=0, top=0):
    # Include the 15x15 blur radius plus one pixel for the 2x2 edge erosion.
    x, y, w, h = cv2.boundingRect(changed)
    x += left
    y += top
    pad = 7 + 1
    return np.s_[max(0, y-pad):y+h+pad, max(0, x-pad):x+w+pad]


def _detail_regions(changed, region):
    # Try one split along the longer axis on large, widely spread changes.
    # Each half contains an extremum of the original bounding rectangle.
    mask = changed[region]
    if mask.size < _MIN_SPLIT_SAVINGS:
        return (region,)
    height, width = mask.shape
    top, left = region[0].start, region[1].start
    if width >= height:
        mid = width // 2
        first = _padded_region(mask[:, :mid], left, top)
        second = _padded_region(mask[:, mid:], left+mid, top)
        axis = 1
    else:
        mid = height // 2
        first = _padded_region(mask[:mid], left, top)
        second = _padded_region(mask[mid:], left, top+mid)
        axis = 0
    # Never apply a crop's artificial border to changes in the other half.
    if first[axis].stop > second[axis].start:
        return (region,)
    if mask.size - changed[first].size - changed[second].size < _MIN_SPLIT_SAVINGS:
        return (region,)
    return first, second


def _component_stats(mask, region, changed):
    # A single foreground component has no ordering ambiguity. Limit the
    # extra labeling pass on multi-component frames to 1/16 of the image.
    if mask.size * 16 <= changed.size:
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        if count == 2:
            stats[1, 0] += region[1].start
            stats[1, 1] += region[0].start
            return stats[1:]

    # Preserve OpenCV's full-frame label order for tracking. The change
    # buffer is already zero everywhere outside the padded rectangle.
    if mask.shape != changed.shape:
        changed[region] = mask
        mask = changed
    return cv2.connectedComponentsWithStats(mask, 8)[2][1:]


class NativeMotion:
    def __init__(self):
        self.background=None;self.last_pts=None
    def update(self,image,pts):
        gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY) if image.ndim==3 else image
        reset=self.background is None or self.background.shape!=gray.shape or self.last_pts is None or not 0<pts-self.last_pts<.1
        self.last_pts=pts
        if reset:
            self.background=gray.astype(np.float32)
            return [],dict(warming=True,global_change=False)
        difference=cv2.absdiff(gray,cv2.convertScaleAbs(self.background))
        # The background is updated for every real frame, never a sampled preview.
        cv2.accumulateWeighted(gray,self.background,.04)
        h,w=gray.shape;boxes=[]
        # Every difference above 15 is also in the motion mask. Only count
        # those pixels separately when the mask could exceed the 20% gate.
        changed=cv2.compare(difference,8,cv2.CMP_GE)
        count=cv2.countNonZero(changed)
        if count==0:
            return [],dict(warming=False,global_change=False,candidate_count=0)
        limit=w*h*.2
        global_change=count>limit and bool(np.count_nonzero(difference>15)>limit)
        # Erosion distributes over intersection. If no changed pixels survive
        # the opening's erosion, neither detail scale can contribute a box.
        kernel=np.ones((2,2),np.uint8)
        changed=cv2.erode(changed,kernel)
        if not cv2.hasNonZero(changed):
            return [],dict(warming=False,global_change=global_change,candidate_count=0)
        region=_padded_region(changed)
        # Fine edges alone disappear with modest motion blur. A second local
        # contrast scale preserves compact soft silhouettes without treating
        # broad cloud gradients or exposure changes as objects.
        for part in _detail_regions(changed,region):
            local=gray[part]
            fine_detail=cv2.absdiff(local,cv2.GaussianBlur(local,(5,5),1))
            soft_detail=cv2.absdiff(local,cv2.GaussianBlur(local,(15,15),3))
            detail=cv2.max(fine_detail,soft_detail)
            edges=cv2.erode(cv2.compare(detail,5,cv2.CMP_GE),kernel)
            pixels=changed[part]
            cv2.bitwise_and(pixels,edges,dst=pixels)
        # Both dilations together expand foreground by at most two pixels,
        # well inside the blur padding except at the actual frame edges.
        mask=changed[region]
        # Dilation cannot create foreground in an empty mask. A uniform
        # exposure change can still trigger capture without any boxes.
        if cv2.hasNonZero(mask):
            mask=cv2.dilate(mask,kernel)
            mask=cv2.dilate(mask,np.ones((3,3),np.uint8))
            for x,y,bw,bh,area in _component_stats(mask,region,changed):
                if area<6 or min(bw,bh)<3:continue
                # Size alone cannot distinguish a cloud from a nearby bird. Keep
                # coherent large silhouettes for classification, just like small ones.
                boxes.append([int(x),int(y),int(bw),int(bh)])
        return boxes,dict(warming=False,global_change=global_change,candidate_count=len(boxes))
