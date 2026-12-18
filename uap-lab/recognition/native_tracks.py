"""Conservative trajectory proposals, explicitly distinct from human-confirmed tracks."""
import math
import numpy as np
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
import ctypes as ct

try:
    nearby=ct.CDLL(str(Path(__file__).resolve().with_name('track_sweep.dylib'))).sweep
    _vector=np.ctypeslib.ndpointer(np.float64,ndim=1,flags='C_CONTIGUOUS')
    _output=np.ctypeslib.ndpointer(np.int32,ndim=1,flags=('C_CONTIGUOUS','WRITEABLE'))
    nearby.argtypes=[ct.c_int]*2+[_vector]*7+[ct.c_double]*4+[ct.c_int]+[_output]*2
    nearby.restype=ct.c_int
except (OSError, AttributeError):
    nearby = None

try:
    reduce_pairs=ct.CDLL(str(Path(__file__).resolve().with_name('track_two.dylib'))).retain_two
    _indices=np.ctypeslib.ndpointer(np.intp,ndim=1,flags='C_CONTIGUOUS')
    _scores=np.ctypeslib.ndpointer(np.float64,ndim=1,flags='C_CONTIGUOUS')
    _costs=np.ctypeslib.ndpointer(np.float64,ndim=2,flags=('C_CONTIGUOUS','WRITEABLE'))
    _ids=np.ctypeslib.ndpointer(np.intp,ndim=2,flags=('C_CONTIGUOUS','WRITEABLE'))
    reduce_pairs.argtypes=[ct.c_size_t,ct.c_ssize_t,
        np.ctypeslib.ndpointer(np.int32,ndim=1,flags='C_CONTIGUOUS'),
        _indices,_scores,_indices,_costs,_ids,_costs,_ids]
    reduce_pairs.restype=None
except (OSError,AttributeError):
    reduce_pairs=None


class _TwoBest:
    """Keep just the winner and runner-up per box and track across all tiles."""

    def __init__(self,n,keys):
        m=len(keys)
        self.keys=keys
        # Remain correct across restored state and serial-width changes.
        self.rank=np.empty(m,np.intp)
        self.rank[sorted(range(m),key=keys.__getitem__)]=np.arange(m,dtype=np.intp)
        self.box_cost=np.full((n,2),np.inf)
        self.box_id=np.full((n,2),-1,np.intp)
        self.track_cost=np.full((m,2),np.inf)
        self.track_id=np.full((m,2),-1,np.intp)

    def add(self,first,rows,cols,cost):
        reduce_pairs(len(rows),first,rows,cols,cost,self.rank,
                     self.box_cost,self.box_id,self.track_cost,self.track_id)

    def finish(self,margin):
        # Ambiguity in either direction splits even a non-mutual link.
        rows=np.flatnonzero(self.box_id[:,0]>=0)
        cols=self.box_id[rows,0]
        forward=self.box_cost[rows]
        reverse=self.track_cost[cols]
        split=((forward[:,1]-forward[:,0]<margin) |
               (reverse[:,1]-reverse[:,0]<margin))
        linked=(self.track_id[cols,0]==rows) & ~split
        return (dict(zip(rows[linked].tolist(),(self.keys[j] for j in cols[linked].tolist()))),
                set(rows[split].tolist()))


# Optional CPython helper next to this module, never loaded from sys.path.

def _load_rows():
    path=Path(__file__).resolve().with_name('_direct_rows'+EXTENSION_SUFFIXES[0])
    if not path.is_file():
        return None
    try:
        spec=spec_from_file_location('_direct_rows',path)
        module=module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.prepare
    except (ImportError,OSError,AttributeError):
        return None

_prepare_rows=_load_rows()
_FIELDS=('cx','cy','vx','vy','pts','box')


def _gate(size, track_size, vx, vy, dt):
    return np.maximum(24, 3*np.maximum(size, track_size)) + np.minimum(80, np.hypot(vx, vy)*dt)


def _single_match(box, tracks, pts):
    # With at most one pair there is no runner-up in either direction.
    # Keep float64 and NumPy hypot even here for rounding at the gate.
    x, y, w, h = map(float, box)
    if w <= 0 or h <= 0:
        raise ValueError('Invalid object dimensions')
    if not tracks:
        return {}
    key, track = next(iter(tracks.items()))
    dt = float(pts) - float(track['pts'])
    vx, vy = float(track['vx']), float(track['vy'])
    px = float(track['cx']) + vx*dt
    py = float(track['cy']) + vy*dt
    gate = _gate(np.maximum(w, h), float(max(track['box'][2:])), vx, vy, dt)
    distance = np.hypot(x + w/2 - px, y + h/2 - py)
    return {0: key} if distance <= gate else {}


def _tile_pairs(distance, gate):
    """Yield admitted pairs and their normalized costs in row-major order."""
    rows, cols = np.nonzero(distance <= gate)
    # Gathering two arrays costs more than scalar division for sparse tiles.
    if len(rows) < 12:
        return ((r, c, float(distance[r, c] / gate[r, c]))
                for r, c in zip(rows.tolist(), cols.tolist()))
    costs = np.divide(distance[rows, cols], gate[rows, cols])
    return zip(rows.tolist(), cols.tolist(), costs.tolist())


class NativeTracks:
    def __init__(self,generation,max_gap=.15):
        self.generation=generation;self.max_gap=max_gap;self.tracks={};self.serial=0;self.last_sequence=None;self.last_pts=None
    def update(self,sequence,pts,boxes):
        if self.last_sequence is not None and (sequence<=self.last_sequence or pts<=self.last_pts):raise ValueError('Track input repeated or reversed')
        discontinuity=self.last_sequence is not None and sequence!=self.last_sequence+1
        if discontinuity:self.tracks={}
        self.last_sequence=sequence;self.last_pts=pts
        self.tracks={key:t for key,t in self.tracks.items() if pts-t['pts']<=self.max_gap}
        by_box={};by_track={};best=None;assigned={}
        if len(boxes)==1 and len(self.tracks)<=1:
            assigned=_single_match(boxes[0],self.tracks,pts)
        elif boxes:
            b=np.asarray(boxes,dtype=np.float64)
            if np.any(b[:,2:]<=0):raise ValueError('Invalid object dimensions')
            if self.tracks:
                keys=list(self.tracks);values=[self.tracks[k] for k in keys]
                # A declined or partially written matrix is never used.
                t=None
                if _prepare_rows is not None and 128<=len(keys)<=65536:
                    try:
                        t=np.empty((len(keys),6),dtype=np.float64)
                        if _prepare_rows(keys,values,_FIELDS,t) is not True:
                            t=None
                    except (MemoryError,BufferError,OverflowError,ValueError,TypeError):
                        t=None
                if t is None:
                    t=np.asarray([[v['cx'],v['cy'],v['vx'],v['vy'],v['pts'],max(v['box'][2:])] for v in values],dtype=np.float64)
                dt=pts-t[:,4];px=t[:,0]+t[:,2]*dt;py=t[:,1]+t[:,3]*dt
                # The optional broad phase only removes geometrically impossible pairs.
                # Keep the original path for small sets and unbuilt installations.
                if nearby is None or len(b)*len(t)<4096 or len(t)>1000000:
                    # Same gates and ambiguity rules, evaluated in bounded NumPy tiles.
                    for first in range(0,len(b),64):
                        bb=b[first:first+64];cx=bb[:,0]+bb[:,2]/2;cy=bb[:,1]+bb[:,3]/2
                        gate=_gate(np.maximum(bb[:,2],bb[:,3])[:,None],t[:,5],t[:,2],t[:,3],dt)
                        distance=np.hypot(cx[:,None]-px,cy[:,None]-py)
                        for row,col,cost in _tile_pairs(distance,gate):
                            i=first+row;key=keys[col]
                            by_box.setdefault(i,[]).append((cost,key));by_track.setdefault(key,[]).append((cost,i))
                else:
                    if reduce_pairs is not None:best=_TwoBest(len(b),keys)
                    cx=b[:,0]+b[:,2]/2;cy=b[:,1]+b[:,3]/2
                    size=np.maximum(b[:,2],b[:,3])
                    velocity=np.minimum(80,np.hypot(t[:,2],t[:,3])*dt)
                    tracksize=t[:,5].copy()
                    # One sorted axis per frame. Translate all returned columns
                    # back to insertion order before exact distances and ties.
                    order=np.argsort(px,kind='stable')
                    args=[values[order] for values in (px,py,tracksize,velocity)]
                    max_size=float(tracksize.max())
                    max_velocity=float(velocity.max())
                    for first in range(0,len(b),128):
                        sl=slice(first,first+128)
                        x,y,z=cx[sl],cy[sl],size[sl]
                        cap=min(len(x)*len(t),max(4096,len(t)*8))
                        # Retry this entire tile before consuming any of its pairs.
                        while True:
                            rows=np.empty(cap,np.int32);cols=np.empty(cap,np.int32)
                            n=nearby(len(x),len(t),x,y,z,*args,24,3,max_size,max_velocity,cap,rows,cols)
                            if n>=0:break
                            cap=min(cap*2,len(x)*len(t))
                        i=rows[:n];j=order[cols[:n]]
                        gate=np.maximum(24,3*np.maximum(z[i],tracksize[j]))+velocity[j]
                        dist=np.hypot(x[i]-px[j],y[i]-py[j])
                        ok=dist<=gate
                        if best is not None:
                            best.add(first,i[ok],j[ok],dist[ok]/gate[ok])
                            continue
                        for row,col,cost in zip(i[ok].tolist(),j[ok].tolist(),(dist[ok]/gate[ok]).tolist()):
                            idx=first+row;key=keys[col]
                            by_box.setdefault(idx,[]).append((cost,key));by_track.setdefault(key,[]).append((cost,idx))
        ambiguous=set();ranked_tracks=set()
        for i,options in by_box.items():
            options.sort();cost,key=options[0]
            # Ambiguous crossings create reviewable splits rather than false identity certainty.
            if len(options)>1 and options[1][0]-cost<.15:
                ambiguous.add(i)
                continue
            # All tiles are complete. Boxes competing for a track share its ranking.
            reverse=by_track[key]
            if len(reverse)>1:
                if key not in ranked_tracks:
                    reverse.sort()
                    ranked_tracks.add(key)
                if reverse[1][0]-reverse[0][0]<.15:
                    ambiguous.add(i)
                    continue
            if reverse[0][1]==i:assigned[i]=key
        if best is not None:
            assigned,ambiguous=best.finish(.15)
        observations=[]
        for i,box in enumerate(boxes):
            x,y,w,h=box;cx,cy=x+w/2,y+h/2;key=assigned.get(i);old=self.tracks.get(key);direction_change=None;shape_change=None
            if old:
                dt=pts-old['pts'];vx=(cx-old['cx'])/dt;vy=(cy-old['cy'])/dt
                if math.hypot(vx,vy)>1 and math.hypot(old['vx'],old['vy'])>1:
                    dot=(vx*old['vx']+vy*old['vy'])/(math.hypot(vx,vy)*math.hypot(old['vx'],old['vy']));direction_change=math.degrees(math.acos(max(-1,min(1,dot))))
                shape_change=dict(area_ratio=w*h/(old['box'][2]*old['box'][3]),aspect_ratio_change=(w/h)/(old['box'][2]/old['box'][3]))
                observed=old['observed']+1;first=old['first'];gap_frames=sequence-old['sequence']-1
            else:
                self.serial+=1;key=f'{self.generation}:proposal-{self.serial:08d}';vx=vy=0;observed=1;first=sequence;gap_frames=0
            self.tracks[key]=dict(cx=cx,cy=cy,vx=vx,vy=vy,pts=pts,box=box,sequence=sequence,observed=observed,first=first,temporal_history=list(old.get('temporal_history',[])) if old else [])
            observations.append(dict(proposed_track_id=key,track_status='suggested',human_confirmed=False,sequence=sequence,pts_seconds=pts,box=box,center=[cx,cy],velocity_pixels_per_second=[vx,vy],direction_change_degrees=direction_change,box_shape_change=shape_change,observation_count=observed,first_sequence=first,missing_observations=gap_frames,ambiguous_link=i in ambiguous,source_discontinuity=discontinuity))
        return observations
