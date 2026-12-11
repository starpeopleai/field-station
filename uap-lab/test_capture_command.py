import threading
import unittest
import urllib.error
from unittest.mock import Mock, patch

from live_monitor import LiveMonitor


class CaptureCommandTests(unittest.TestCase):
    def setUp(self):
        self.monitor = object.__new__(LiveMonitor)
        self.monitor.capture_command_lock = threading.Lock()
        self.monitor.station = Mock()
        self.sleep = patch("live_monitor.time.sleep")
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def test_reset_before_delivery_retries_the_requested_mode(self):
        self.monitor.station.side_effect = [
            urllib.error.URLError(ConnectionResetError(54, "Connection reset by peer")),
            {"capture_paused": True, "pending": False},
            {"paused": False, "pending": True},
        ]
        self.assertEqual(self.monitor.pause_capture({"paused": False}), {"paused": False, "pending": True})
        self.assertEqual([call.args[0] for call in self.monitor.station.call_args_list],
                         ["/api/capture/pause", "/api/capture/state", "/api/capture/pause"])

    def test_lost_acknowledgment_reads_state_without_repeating_the_write(self):
        self.monitor.station.side_effect = [
            ConnectionResetError(), {"capture_paused": True, "pending": False}]
        self.assertEqual(self.monitor.pause_capture({"paused": True}), {"paused": True, "pending": False})
        self.assertEqual(self.monitor.station.call_count, 2)

    def test_outage_is_bounded_and_validation_errors_are_final(self):
        self.monitor.station.side_effect = ConnectionResetError()
        with self.assertRaisesRegex(ConnectionError, "could not confirm"):
            self.monitor.pause_capture({"paused": False})
        self.assertEqual(self.monitor.station.call_count, 6)
        self.monitor.station.reset_mock()
        self.monitor.station.side_effect = ValueError("Access denied")
        with self.assertRaisesRegex(ValueError, "Access denied"):
            self.monitor.pause_capture({"paused": True})
        self.assertEqual(self.monitor.station.call_count, 1)
