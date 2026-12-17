"""Verify snapshot delivery independently of the Git push."""
import json
import os
import re
import subprocess
import time
import urllib.request

REPO = 'starpeopleai/field-station'
BRANCH = 'public-snapshot'
ORIGIN = 'https://data.starpeople.ai/'
WORKFLOW = 'dynamic/pages/pages-build-deployment'


class DeliveryError(RuntimeError):
    pass


def api(path, *, request=False):
    command = ['gh', 'api', f'repos/{REPO}/{path}']
    if request:
        command.extend(['--method', 'POST'])
    env = dict(os.environ, GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1')
    cache = env.get('XDG_CACHE_HOME') or env.get('TMPDIR')
    if cache:
        env.setdefault('GH_CACHE_DIR', os.path.join(cache, 'snapshot-gh'))
    return json.loads(subprocess.check_output(command, timeout=20, env=env))


def current(sha):
    if api('branches/' + BRANCH)['commit']['sha'] != sha:
        raise DeliveryError('Snapshot superseded')


def latest(sha):
    rows = api(f'actions/runs?branch={BRANCH}&head_sha={sha}&per_page=20')['workflow_runs']
    matches = (row for row in rows if row['path'] == WORKFLOW and
               row['head_sha'] == sha and row['head_branch'] == BRANCH and row['event'] == 'dynamic')
    return max(matches, key=lambda row: row['id'], default=None)


def public_matches(sha, expected):
    url = ORIGIN + 'snapshot/manifest.json?revision=' + sha
    req = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=12) as response:
        return (response.status == 200 and response.url == url
                and response.read(len(expected) + 1) == expected)


def verify(sha, expected, progress, *, timeout=420, interval=20):
    if not re.fullmatch('[0-9a-f]{40}', sha) or not expected:
        raise ValueError('Missing snapshot identity')
    deadline = time.monotonic() + timeout
    requested_for = None
    while time.monotonic() < deadline:
        try:
            run = latest(sha)
            if not run:
                progress('waiting_for_pages', None)
            else:
                rid = run['id']
                result = run['conclusion']
                if run['status'] != 'completed':
                    progress(run['status'], rid)
                elif result == 'success':
                    if public_matches(sha, expected):
                        current(sha)
                        return rid
                    progress('waiting_for_public_manifest', rid)
                elif result in ('failure', 'timed_out'):
                    if requested_for is None:
                        config = api('pages')
                        if (config['source'] != {'branch': BRANCH, 'path': '/'}
                                or config['html_url'] != ORIGIN):
                            raise DeliveryError('Unexpected Pages source or destination')
                        current(sha)
                        # Recheck immediately before requesting a fresh Pages build.
                        # A lost HTTP response must not trigger repeated submissions.
                        fresh = latest(sha)
                        if (fresh and fresh['id'] == rid and fresh['status'] == 'completed'
                                and fresh.get('run_attempt') == run.get('run_attempt')
                                and fresh['conclusion'] == result):
                            requested_for = rid
                            progress('requesting_pages_rebuild', rid)
                            api('pages/builds', request=True)
                    elif requested_for != rid:
                        raise DeliveryError(f'Pages rebuild {rid} failed')
                    else:
                        progress('waiting_for_rebuild', rid)
                else:
                    raise DeliveryError(f'Pages run {rid} ended with {result}')
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            progress('checking_again_' + type(exc).__name__, None)
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    raise DeliveryError('Timed out waiting for the public snapshot')


def confirm(site, status, last_success):
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=site, text=True, timeout=15).strip()
    manifest = (site / 'snapshot/manifest.json').read_bytes()
    if manifest != subprocess.check_output(['git', 'show', 'HEAD:snapshot/manifest.json'], cwd=site, timeout=15):
        raise DeliveryError('Manifest changed after push')
    value = json.loads(manifest)
    def progress(phase, run):
        row = dict(state='deploying', commit=sha, pages_run=run, phase=phase,
                   last_success_epoch=last_success, checked_epoch=time.time())
        status(**row)
        print(json.dumps(row), flush=True)
    progress('pushed', None)
    run = verify(sha, manifest, progress)
    row = dict(state='published', commit=sha, pages_run=run, verified=True,
               last_success_epoch=value['captured_epoch'], objects=value['objects'],
               finished_epoch=time.time())
    status(**row)
    print(json.dumps(row), flush=True)
