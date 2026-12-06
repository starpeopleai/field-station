"""Build complete read-only dashboard reports outside the HTTP process."""
import json
import multiprocessing
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

ROUTES = {'/api/provisional', '/api/model-metrics', '/api/observation-metrics'}
_lock = threading.Lock()
_pools = {}
_pending = {}


def build(route):
    import lab

    if route == '/api/provisional':
        from provisional_queue import listing
        report = {'jobs': listing()}
    elif route == '/api/observation-metrics':
        from observation_metrics import response
        report = response(lab.DATA)
    elif route == '/api/model-metrics':
        history = lab.read(lab.ROOT.parent / 'auto-training/metrics.json',
                           {'points': [], 'updated_epoch': None})
        releases = {}
        for path in (lab.DATA.parent / 'notifications/model-releases').glob('*/release.json'):
            release = lab.read(path, {})
            if release.get('state') == 'deployed' and release.get('health_verified'):
                releases[release['version']] = release.get('deployed_epoch')
        report = dict(history, releases=releases)
    else:
        raise ValueError('Unknown dashboard report')
    return json.dumps(report).encode()


def render(route):
    if route not in ROUTES:
        raise ValueError('Unknown dashboard report')
    with _lock:
        pool = _pools.get(route)
        if pool is None:
            pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context('spawn'))
            _pools[route] = pool
        future = _pending.get(route)
        if future is None:
            try:
                future = pool.submit(build, route)
            except BrokenProcessPool:
                pool.shutdown(wait=False, cancel_futures=True)
                del _pools[route]
                raise
            _pending[route] = future
    try:
        return future.result()
    except BrokenProcessPool:
        with _lock:
            if _pools.get(route) is pool:
                pool.shutdown(wait=False, cancel_futures=True)
                del _pools[route]
        raise
    finally:
        with _lock:
            if _pending.get(route) is future:
                del _pending[route]
