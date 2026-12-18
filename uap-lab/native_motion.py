"""Native-resolution, every-frame candidate detector. Candidates are not anomalies."""
import cv2
import numpy as np


# Splitting, compacting or cropping a mask must save substantial work.
_MIN_SPLIT_SAVINGS = 128 * 1024
_MOTION_THRESHOLD = 8
# The 15x15 blur radius plus one pixel for the 2x2 edge erosion.
_DETAIL_PAD = 7 + 1


def _motion_rows(difference):
    # Probe the differences before building a mask. Every omitted pixel
    # is below both the motion and the exposure thresholds.
    height = difference.shape[0]
    if difference.size < 2 * _MIN_SPLIT_SAVINGS:
        return 0, height
    step = (height + 7) // 8
    top, bottom = 0, height
    while top < bottom and difference[top:top+step].max() < _MOTION_THRESHOLD:
        top += step
    if top >= bottom:
        return 0, 0
    while bottom - step > top and difference[bottom-step:bottom].max() < _MOTION_THRESHOLD:
        bottom -= step
    # Keep blur context and align the origin with native 2x2 label blocks.
    return max(0, top - _DETAIL_PAD) & ~1, min(height, bottom + _DETAIL_PAD)


def _padded_region(changed, left=0, top=0):
    x, y, w, h = cv2.boundingRect(changed)
    x += left
    y += top
    pad = _DETAIL_PAD
    return np.s_[max(0, y-pad):y+h+pad, max(0, x-pad):x+w+pad]


def _detail_regions(changed, region):
    # Prefer the longer axis. A target crossing its midpoint can still
    # leave a large empty band in the other direction.
    mask = changed[region]
    if mask.size < _MIN_SPLIT_SAVINGS:
        return (region,)
    height, width = mask.shape
    top, left = region[0].start, region[1].start
    longer = 1 if width >= height else 0
    splits = [(axis, mask.shape[axis] // 2) for axis in (longer, 1-longer)]
    # A central target can block both midpoints. Probe two more row
    # gaps only when even a quarter is substantial. Separate row ranges
    # can also be labeled independently in native order.
    quarter = height // 4
    if quarter * width >= _MIN_SPLIT_SAVINGS:
        splits.extend(((0, quarter), (0, height-quarter)))
    for index, (axis, mid) in enumerate(splits):
        if mid <= _DETAIL_PAD:
            break
        if index:
            # Avoid repeated bounding-box scans on dense exposure changes.
            band = slice(mid-_DETAIL_PAD, mid+_DETAIL_PAD)
            if cv2.hasNonZero(mask[:, band] if axis == 1 else mask[band]):
                continue
        if axis == 1:
            first = _padded_region(mask[:, :mid], left, top)
            second = _padded_region(mask[:, mid:], left+mid, top)
        else:
            first = _padded_region(mask[:mid], left, top)
            second = _padded_region(mask[mid:], left, top+mid)
        # Never apply a crop's artificial border to changes in the other half.
        if first[axis].stop > second[axis].start:
            continue
        if mask.size - changed[first].size - changed[second].size >= _MIN_SPLIT_SAVINGS:
            return first, second
        break
    return (region,)


def _filter_detail(local, pixels, kernel):
    # Both blurs are private buffers. Reuse them through edge erosion and
    # release them before labeling, even when the region fills the frame.
    fine = cv2.GaussianBlur(local, (5, 5), 1)
    cv2.absdiff(local, fine, dst=fine)
    soft = cv2.GaussianBlur(local, (15, 15), 3)
    cv2.absdiff(local, soft, dst=soft)
    cv2.max(fine, soft, dst=fine)
    cv2.compare(fine, 5, cv2.CMP_GE, dst=fine)
    cv2.erode(fine, kernel, dst=soft)
    cv2.bitwise_and(pixels, soft, dst=pixels)


def _label_regions(parts, region):
    # Disjoint padded row ranges keep the dilated components separate
    # and let us concatenate labels in native scan order. Side-by-side
    # groups can interleave, so label those together.
    if len(parts) == 2:
        upper, lower = sorted(parts, key=lambda part: part[0].start)
        if upper[0].stop <= lower[0].start:
            return upper, lower
    return (region,)


def _label_mask(changed, region, *, align_right=False):
    # OpenCV labels 8-connected components in 2x2 blocks. Round the
    # origin out to the native block grid to retain full-frame order.
    # Any extra row or column is already zero.
    rows, cols = region
    top, left = rows.start & ~1, cols.start & ~1
    # Odd widths can make labeling slower even after a substantial crop.
    # Extend the crop by at most one column, clipped by the input view.
    right = (cols.stop + 1) & ~1 if align_right else cols.stop
    return changed[top:rows.stop, left:right], top, left


def _filtered_region(changed, details, top, left):
    # Filtering only removes pixels. Find the union in label-mask
    # coordinates without scanning the empty space between detail regions.
    bounds = []
    for rows, cols in details:
        pixels = changed[rows, cols]
        if cv2.hasNonZero(pixels):
            bounds.append(_padded_region(pixels, cols.start-left, rows.start-top))
    if not bounds:
        return None
    if len(bounds) == 1:
        return bounds[0]
    return tuple(slice(min(s.start for s in axis), max(s.stop for s in axis))
                 for axis in zip(*bounds))


def _compact_columns(mask, parts, left):
    # Both padded regions retain their dilation margins. Remove an even
    # number of empty columns to keep the right group on the same 2x2 grid.
    first, second = parts
    gap = (second[1].start - first[1].stop) & ~1
    if gap * mask.shape[0] < _MIN_SPLIT_SAVINGS:
        return mask, 0, 0
    cut = first[1].stop - left
    # Filtering can leave detail on only one side. Compact only if
    # the cropped mask still spans the gap.
    if cut <= 0 or cut + gap >= mask.shape[1]:
        return mask, 0, 0
    return cv2.hconcat([mask[:, :cut], mask[:, cut+gap:]]), cut, gap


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
        # The rounded background is a private uint8 buffer. Reuse it for
        # the difference and then the eroded mask, leaving gray untouched.
        difference=cv2.convertScaleAbs(self.background)
        cv2.absdiff(gray,difference,dst=difference)
        # The background is updated for every real frame, never a sampled preview.
        cv2.accumulateWeighted(gray,self.background,.04)
        h,w=gray.shape;boxes=[]
        offset,end=_motion_rows(difference)
        if end==0:
            return [],dict(warming=False,global_change=False,candidate_count=0)
        if offset or end<h:
            difference=difference[offset:end]
            gray=gray[offset:end]
        # Every difference above 15 is also in the motion mask. Only count
        # those pixels separately when the mask could exceed the 20% gate.
        changed=cv2.compare(difference,_MOTION_THRESHOLD,cv2.CMP_GE)
        count=cv2.countNonZero(changed)
        if count==0:
            return [],dict(warming=False,global_change=False,candidate_count=0)
        # Exposure is always relative to the original frame area.
        limit=w*h*.2
        global_change=count>limit and bool(np.count_nonzero(difference>15)>limit)
        # Erosion distributes over intersection. If no changed pixels survive
        # the opening's erosion, neither detail scale can contribute a box.
        kernel=np.ones((2,2),np.uint8)
        changed=cv2.erode(changed,kernel,dst=difference)
        if not cv2.hasNonZero(changed):
            return [],dict(warming=False,global_change=global_change,candidate_count=0)
        region=_padded_region(changed)
        # Fine edges alone disappear with modest motion blur. A second local
        # contrast scale preserves compact soft silhouettes without treating
        # broad cloud gradients or exposure changes as objects.
        parts=_detail_regions(changed,region)
        # Each half may still span distant targets. Split once more for
        # the blurs only, keeping the original regions for label ordering.
        details=parts
        if len(parts)==2:
            details=_detail_regions(changed,parts[0])+_detail_regions(changed,parts[1])
        for part in details:
            _filter_detail(gray[part],changed[part],kernel)
        # Both dilations together expand foreground by at most two pixels,
        # well inside the blur padding except at the actual frame edges.
        regions=_label_regions(parts,region)
        joined=len(parts)==2 and len(regions)==1
        for bounds in regions:
            mask,top,left=_label_mask(changed,bounds)
            # A broad exposure change may leave only a few compact edges.
            # Trimming just a few columns can slow labeling, so compare
            # actual sizes after padding, block alignment and clipping.
            if mask.size>=_MIN_SPLIT_SAVINGS:
                filtered=_filtered_region(changed,details if joined else (bounds,),top,left)
                if filtered is None:
                    continue
                cropped,y,x=_label_mask(mask,filtered,align_right=True)
                if mask.size-cropped.size>=_MIN_SPLIT_SAVINGS:
                    mask,top,left=cropped,top+y,left+x
            elif not cv2.hasNonZero(mask):
                continue
            cut=gap=0
            if joined:
                mask,cut,gap=_compact_columns(mask,parts,left)
            # The opening's 2x2 dilation followed by 3x3 expansion samples
            # offsets -2 through +1 on each axis, exactly a centered 4x4.
            mask=cv2.dilate(mask,np.ones((4,4),np.uint8))
            for x,y,bw,bh,area in cv2.connectedComponentsWithStats(mask,8)[2][1:]:
                if area<6 or min(bw,bh)<3:continue
                x=int(x)
                if gap and x>=cut:
                    x+=gap
                # Size alone cannot distinguish a cloud from a nearby bird. Keep
                # coherent large silhouettes for classification, just like small ones.
                boxes.append([x+left,int(y)+top+offset,int(bw),int(bh)])
        return boxes,dict(warming=False,global_change=global_change,candidate_count=len(boxes))
