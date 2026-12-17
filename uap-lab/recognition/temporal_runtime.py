"""Every-observation temporal features from explicit measured native frames."""
import json,math
from pathlib import Path
import cv2
import numpy as np
from temporal_model import FEATURES, moving_track, shape_descriptor
from temporal_features_fast import feature_window

def add_shape_descriptors(image, observations):
    """Normalize native grayscale crops together, preserving the training descriptor."""
    if len(observations) < 3 or image.ndim != 2 or image.dtype != np.uint8:
        for obs in observations:
            x, y, w, h = obs['box']
            obs['shape_descriptor'] = shape_descriptor(image[y:y+h, x:x+w])
        return

    # Bound temporary arrays independently of the number of proposals in a frame.
    batch_size = 128
    for start in range(0, len(observations), batch_size):
        batch = observations[start:start+batch_size]
        small = np.empty((len(batch), 8, 8), dtype=np.uint8)
        for obs, dest in zip(batch, small):
            x, y, w, h = obs['box']
            cv2.resize(image[y:y+h, x:x+w], (8, 8), dst=dest, interpolation=cv2.INTER_AREA)

        # For 64 uint8 samples, centering and the sum of squares are exact in float64.
        rows = small.reshape(len(batch), 64).astype(np.float64)
        rows -= rows.mean(axis=1, keepdims=True)
        rows /= np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-12)
        for obs, descriptor in zip(batch, rows.tolist()):
            obs['shape_descriptor'] = descriptor

# 32,768 pairs of 18 float64 features need 4.5 MiB for the squared differences.
_BATCH_PAIRS = 32_768

def _batch_distances(bank, batch):
    # Fill the bounded work array with each vector once per window. This
    # lets subtraction traverse a whole bank at a time instead of repeatedly
    # broadcasting over short feature rows. Keep the original reduction order.
    work = batch[:, None, :].repeat(len(bank), axis=1)
    np.subtract(bank, work, out=work)
    np.square(work, out=work)
    return np.mean(work, axis=2)


class TemporalRuntime:
    def __init__(self,path):
        self.path=Path(path);self.signature=None;self.model_id=None;self.bank=None;self.labels=[];self.scale=None;self.state='needs_temporal_annotations';self.error=None
    def refresh(self):
        try:
            stat=self.path.stat();signature=(stat.st_ino,stat.st_mtime_ns,stat.st_size)
            if signature==self.signature:return
            value=json.loads(self.path.read_text());model=value.get('temporal',{});self.model_id=value.get('id');self.bank=None;self.labels=[];self.scale=None;self.state=model.get('state','needs_temporal_annotations')
            if model.get('state')=='trained':
                if model.get('feature_names')!=FEATURES:raise ValueError('Temporal feature schema mismatch')
                samples=[s for s in model['samples'] if s['label'] not in {'house','antenna','telephone_pole','tree','landscape'}]
                if not samples:
                    self.state='needs_temporal_annotations';self.signature=signature;self.error=None;return
                bank=np.asarray([s['features'] for s in samples],dtype=np.float64);scale=np.asarray(model['scale'],dtype=np.float64)
                if bank.ndim!=2 or bank.shape[1]!=len(FEATURES) or len(bank)==0 or scale.shape!=(len(FEATURES),) or not np.isfinite(bank).all() or not np.isfinite(scale).all() or np.any(scale<=0):raise ValueError('Invalid temporal model parameters')
                self.bank=bank/scale;self.scale=scale;self.labels=[s['label'] for s in samples]
            self.signature=signature;self.error=None
        except (OSError,ValueError,KeyError,TypeError) as exc:
            self.bank=None;self.state='unavailable';self.error=str(exc)
    def vector(self,observation,track,pts,width,height):
        x,y,w,h=observation['box'];point=dict(time=pts,bounds=dict(x=x/width,y=y/height,w=w/width,h=h/height),shape_descriptor=observation['shape_descriptor'])
        history=track.get('temporal_history',[])
        if history and pts<=history[-1]['time']:raise ValueError('Temporal observations must increase')
        history=[*history,point][-3:];track['temporal_history']=history
        if len(history)<3 or self.bank is None:return None
        return np.asarray(feature_window(history),dtype=np.float64)/self.scale
    def result(self,track,distances):
        history=track['temporal_history'];index=int(np.argmin(distances));distance=float(distances[index])
        if self.labels[index]=='satellite' and not moving_track(history):
            return None
        return dict(model_id=self.model_id,nearest_label=self.labels[index],distance=distance,observations=3,first_pts=history[0]['time'],last_pts=history[-1]['time'],role='uncalibrated_motion_similarity',capture_control=False)
    def observe(self,observation,track,pts,width,height):
        vector=self.vector(observation,track,pts,width,height)
        if vector is None:return None
        distances=np.mean((self.bank-vector)**2,axis=1);index=int(np.argmin(distances));distance=float(distances[index])
        return self.result(track,distances)
    def observe_many(self,observations,tracks,pts,width,height):
        selected=[];vectors=[]
        for observation in observations:
            track=tracks[observation['proposed_track_id']]
            vector=self.vector(observation,track,pts,width,height)
            if vector is not None:selected.append((observation,track));vectors.append(vector)
        if not vectors:return
        # Search the entire bank for each vector to preserve first-match ties.
        # A bank larger than the pair budget is processed one vector at a time.
        batch_size=max(1,min(128,_BATCH_PAIRS//len(self.bank)))
        for start in range(0,len(vectors),batch_size):
            batch=np.asarray(vectors[start:start+batch_size])
            distances=_batch_distances(self.bank,batch)
            for (observation,track),row in zip(selected[start:start+batch_size],distances):
                result=self.result(track,row)
                if result is not None:observation['temporal']=result
    def status(self):return dict(state=self.state,model_id=self.model_id,windows=len(self.labels),error=self.error,capture_control=False)
