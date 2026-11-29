import unittest
from datetime import datetime, timedelta

from launch_indicator import label


class LaunchClockTests(unittest.TestCase):
    def setUp(self):
        self.launch = datetime.now().replace(hour=23, minute=30, second=0, microsecond=0)
        self.row = {"net": self.launch.astimezone().isoformat(), "net_precision": {"abbrev": "MIN"},
                    "status": {"id": 6}}

    def test_elapsed_across_midnight_and_expiry(self):
        for seconds, expected in [(0, "Launched just now"), (60, "Launched 1 minute ago"),
                                  (3599, "Launched 59 minutes ago"), (3600, "Launched 1 hour ago"),
                                  (7199, "Launched 1 hour ago"), (7200, "No launch scheduled")]:
            with self.subTest(seconds=seconds):
                self.assertEqual(label([self.row], self.launch.timestamp()+seconds)["text"], expected)

    def test_pending_and_next_launch(self):
        later = dict(self.row, net=(self.launch + timedelta(hours=3)).astimezone().isoformat(),
                     status={"id": 1})
        pending = dict(self.row, status={"id": 1})
        self.assertEqual(label([pending], self.launch.timestamp()+60)["state"], "pending")
        self.assertEqual(label([self.row, later], self.launch.timestamp()+7200)["text"], "Launch in 01:00")

    def test_most_recent_confirmed_launch_wins(self):
        second = dict(self.row, net=(self.launch + timedelta(minutes=15)).astimezone().isoformat())
        self.assertEqual(label([self.row, second], self.launch.timestamp()+1800)["text"], "Launched 15 minutes ago")

    def test_pad_bearing_across_dateline_and_expiry(self):
        center = {'latitude': 0, 'longitude': 179}
        row = dict(self.row, pad={'latitude': '0', 'longitude': '-179'})
        now = self.launch.timestamp()
        self.assertAlmostEqual(label([row], now, center)['pad_bearing_deg'], 90)
        self.assertIsNone(label([row], now+7200, center).get('pad_bearing_deg'))
        for pad in (center, {}, {'latitude': 'nan', 'longitude': 0}):
            self.assertIsNone(label([dict(row,pad=pad)], now, center)['pad_bearing_deg'])

    def test_local_evening_window_and_radar_distance(self):
        now = self.launch.replace(hour=16, minute=0)
        target = now + timedelta(hours=8, minutes=26)
        center = dict(latitude=37.5, longitude=-122.3)
        nearby = dict(self.row, status={"id": 1}, net=target.isoformat(),
                      window_start=(now+timedelta(hours=4)).isoformat(),
                      window_end=(target+timedelta(minutes=13)).isoformat(),
                      pad=dict(latitude=34.63, longitude=-120.61,
                               location={"name": "Vandenberg SFB, CA, USA"}))
        earlier = dict(self.row, status={"id": 1}, net=(now+timedelta(hours=3)).isoformat(),
                       pad=dict(latitude=38.8, longitude=111.6))
        for precision in ("HR", "MIN"):
            remote = dict(earlier, net_precision={"abbrev": precision})
            result = label([remote, nearby], now.timestamp(), center)
            self.assertEqual(result["place"], "Vandenberg SFB")
            self.assertEqual(result["text"], "Launch in 08:26")
        tomorrow = dict(nearby, window_start=target.isoformat())
        self.assertEqual(label([tomorrow], now.timestamp(), center)["state"], "idle")
