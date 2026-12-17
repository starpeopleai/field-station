import subprocess
import unittest
from unittest.mock import Mock, patch
import pages_delivery as pages

SHA = 'a'*40
def run(rid, result, sha=SHA):
    return dict(id=rid, path=pages.WORKFLOW, head_sha=sha, head_branch=pages.BRANCH,
                event='dynamic', status='completed' if result else 'in_progress', conclusion=result)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.enterContext(patch.object(pages.time, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(pages.time, 'sleep', side_effect=self.wait))
        self.api = self.enterContext(patch.object(pages, 'api', side_effect=self.call))
        self.match = self.enterContext(patch.object(pages, 'public_matches', return_value=True))
        self.head = SHA
        self.requests = 0
        self.runs = [run(4, 'failure')]
        self.progress = Mock()

    def wait(self, delay):
        self.clock += delay

    def call(self, path, request=False):
        if request:
            self.assertEqual(path, 'pages/builds')
            self.requests += 1
            self.runs.append(run(5, None))
            return {}
        if path == 'pages':
            return dict(source=dict(branch=pages.BRANCH, path='/'), html_url=pages.ORIGIN)
        if path == 'branches/public-snapshot':
            return dict(commit=dict(sha=self.head))
        self.assertTrue(path.startswith('actions/runs?'))
        return dict(workflow_runs=self.runs)

    def verify(self):
        return pages.verify(SHA, b'manifest', self.progress, timeout=5, interval=1)

    def test_rebuild_and_wait_for_live_manifest(self):
        def transition(phase, rid):
            if phase == 'in_progress':
                self.runs.append(run(6, 'success'))
        self.progress.side_effect = transition
        self.match.side_effect = [False, True]
        self.assertEqual(self.verify(), 6)
        self.assertEqual(self.requests, 1)
        self.assertEqual(self.match.call_count, 2)

    def test_stale_site_is_not_success(self):
        self.runs.append(run(5, 'success'))
        self.match.return_value = False
        with self.assertRaises(pages.DeliveryError): self.verify()
        self.assertEqual(self.requests, 0)

    def test_changed_branch_prevents_rebuild_and_success(self):
        self.head = 'c'*40
        for outcome in ('failure','success'):
            self.runs = [run(4, outcome)]
            with self.assertRaises(pages.DeliveryError): self.verify()
        self.assertEqual(self.requests, 0)

    def test_timeout_during_post_cannot_duplicate(self):
        def uncertain(path, request=False):
            if request:
                self.requests += 1
                raise subprocess.TimeoutExpired('gh', 20)
            return self.call(path)
        self.api.side_effect = uncertain
        with self.assertRaises(pages.DeliveryError): self.verify()
        self.assertEqual(self.requests, 1)

    def test_failed_rebuild_stops(self):
        def fail(phase, rid):
            if phase == 'in_progress': self.runs.append(run(6, 'failure'))
        self.progress.side_effect = fail
        with self.assertRaisesRegex(pages.DeliveryError, 'rebuild 6 failed'): self.verify()
        self.assertEqual(self.requests, 1)

    def test_unrelated_runs_and_cancellation_never_trigger_rebuild(self):
        for row in (run(4,'failure','b'*40), dict(run(4,'failure'),path='test.yml'),
                    run(4,'cancelled'), run(4,None)):
            self.runs = [row]
            with self.assertRaises(pages.DeliveryError): self.verify()
        self.assertEqual(self.requests, 0)

    def test_recheck_avoids_racing_another_rebuild(self):
        seq = iter([run(4,'failure'),run(5,None),run(5,'success')])
        with patch.object(pages,'latest',side_effect=lambda sha:next(seq)):
            self.assertEqual(self.verify(),5)
        self.assertEqual(self.requests,0)
