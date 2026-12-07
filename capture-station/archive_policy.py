"""Public uploads require a completed anomalous web review and both video versions."""
def eligible(manifest,decision=None):
    if manifest.get('validation') or manifest.get('capture_origin')=='validation' or manifest.get('archive_withdrawn'):return False
    decision=decision or {}
    return bool(decision.get('schema')==2 and decision.get('source')=='station_web_ui' and decision.get('session_id')==manifest.get('id') and decision.get('human_confirmed') is True and decision.get('confirmed_anomalous') is True and decision.get('bundle_ready') is True and isinstance(decision.get('videos'),list) and sorted(decision['videos'])==sorted({'video.mp4','video-annotated.mp4'}) and isinstance(decision.get('reviewed_epoch'),(int,float)))


def packaged_metadata(value):
    """Exclude manual camera pointing while preserving independent measurements."""
    if isinstance(value, list):
        return [packaged_metadata(item) for item in value]
    if not isinstance(value, dict):
        return value
    clean = {}
    for key, item in value.items():
        if key in ('camera_pointing', 'camera_azimuth_deg', 'camera_elevation_deg', 'camera-pointing.json'):
            continue
        if key == 'camera_fov' and isinstance(item, dict):
            item = {k: v for k, v in item.items() if k not in ('elevation_deg', 'azimuth_span_deg')}
        clean[key] = packaged_metadata(item)
    return clean
