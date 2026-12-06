import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard_reports


class DashboardReportTests(unittest.TestCase):
    def test_queue_report_reads_new_values_on_the_next_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = root / 'sessions' / 'sample'
            queue = root / 'data' / 'provisional-queue'
            session.mkdir(parents=True)
            queue.mkdir(parents=True)
            (session / 'provisional.json').write_text(json.dumps({'session_id': 'sample', 'created': 1}))
            (session / 'manifest.json').write_text(json.dumps({'state': 'completed'}))
            with patch.dict(os.environ, UAP_LAB_DATA=str(root / 'data'), CAPTURE_STATION_ROOT=tmp):
                try:
                    for state in ('queued', 'review_required'):
                        (queue / 'sample.json').write_text(json.dumps({'state': state}))
                        report = json.loads(dashboard_reports.render('/api/provisional'))
                        self.assertEqual(len(report['jobs']), 1)
                        self.assertEqual(report['jobs'][0]['state'], state)
                        self.assertEqual(report['jobs'][0]['recording_state'], 'completed')
                finally:
                    pool = dashboard_reports._pools.pop('/api/provisional', None)
                    if pool is not None:
                        pool.shutdown()
