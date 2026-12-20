import copy
import json
import math
import unittest

if __package__:
    from .recognition_timeliness import observations, replay, finite_json
else:
    from recognition_timeliness import observations, replay, finite_json


def poll(t, lag=70, **status):
    s = dict(model="model", generation="one", updated_epoch=t, phase="shadow_analysis",
             integrity_ok=True, detection_schedule_enabled=True, last_sequence=t,
             last_pts_seconds=t - lag, durable_sequence=90, backlog_frames=7)
    s.update(status)
    return dict(epoch=t, recognition=s, capture=dict(
        last_frame_epoch=t, captured_frames=t + 101, last_pts_seconds=t,
        device_dropped_frames=0, overwritten_frames=0, inferred_missing_frames=0))


def stream(t, **status):
    r = poll(t, runtime_ready=True, **status)
    return dict(slot=t, t=t, mono=t, s=r["recognition"], h=r["capture"])


def run_rows(*rows, kind="telemetry"):
    return list(replay([observations(kind, rows)]))


def deployment(*times):
    return dict(version="model", passed=True,
                baseline_health=dict(generation="one", last_sequence=105),
                samples=[dict(healthy=True, elapsed_seconds=5 * (i + 1),
                              health=dict(model="model", generation="one", updated_epoch=t,
                                          phase="shadow_analysis", last_sequence=t,
                                          runtime_ready=True, latency_seconds=100))
                         for i, t in enumerate(times)])


class TimelinessTests(unittest.TestCase):
    def test_thresholds_require_two_advances_and_update_clock(self):
        def warns(lag=70, update=110):
            return run_rows(poll(100), poll(105, lag), poll(110, 61, updated_epoch=update))[-1]["warning"]
        self.assertFalse(warns(60))
        self.assertTrue(warns(60.001))
        self.assertFalse(warns(update=109.999))
        self.assertFalse(run_rows(poll(100), poll(105))[-1]["warning"])
        self.assertFalse(run_rows(poll(100), poll(105), poll(110, 60))[-1]["warning"])

    def test_raw_progress_is_independent_of_readiness_and_checkpoint(self):
        a, b, c = run_rows(poll(100), poll(105), poll(110))
        self.assertIsNone(c["runtime"]["ready"])
        self.assertEqual(c["runtime"]["progress"], "advanced")
        self.assertEqual(c["analysis_gap"], 100)
        self.assertEqual(c["reported_backlog"], 7)
        self.assertEqual(c["durable_gap"], 120)
        self.assertEqual(c["analysis_to_durable"], 20)
        self.assertEqual(b["durable_progress"], "plateau")
        self.assertTrue(c["warning"])
        d = run_rows(poll(110), poll(115, durable_sequence=100))[-1]
        self.assertEqual(d["durable_progress"], "advanced")
        self.assertIsNone(run_rows(poll(100, durable_sequence=None))[0]["durable_gap"])

    def test_same_update_cannot_vote_even_as_capture_moves(self):
        rows = [stream(t) for t in range(100, 109)]
        for row in rows[2:-1]:
            row["s"] = rows[1]["s"]
        results = run_rows(*rows, kind="stream")
        self.assertEqual(results[-2]["freshness"], "stale")
        self.assertTrue(all(x["step"] == "repeat" and not x["warning"] for x in results[2:-1]))
        self.assertTrue(results[-1]["warning"])
        rows[4]["h"]["last_frame_epoch"] -= 4
        self.assertFalse(run_rows(*rows, kind="stream")[-1]["warning"])

    def test_incompatible_advances_break_warning_continuity(self):
        for section, key, value in (
            ("recognition", "last_pts_seconds", 35),
            ("capture", "last_pts_seconds", 105),
            ("recognition", "analyzed_frames", 1),
        ):
            with self.subTest(section=section, key=key):
                rows = [poll(t, analyzed_frames=t) for t in range(100, 126, 5)]
                rows[2][section][key] = value
                results = run_rows(*rows)
                self.assertEqual(results[2]["runtime"]["progress"], "advanced")
                self.assertIsNone(results[2]["anchor_epoch"])
                self.assertEqual(results[3]["step"], "initial")
                self.assertEqual([r["warning"] for r in results], [False] * 5 + [True])

    def test_fresh_repeats_update_outstanding_work_without_voting(self):
        first = stream(100, last_sequence=200, durable_sequence=200,
                       last_pts_seconds=100, backlog_frames=0)
        rows = [first]
        for t in range(101, 105):
            row = stream(t)
            row["s"] = first["s"]
            rows.append(row)
        rows.append(stream(105, generation="two"))
        results = run_rows(*rows, kind="stream")
        for r in results[1:-1]:
            self.assertEqual(r["step"], "repeat")
            self.assertFalse(r["warning"])
            self.assertIsNone(r["anchor_epoch"])
        self.assertEqual(results[-2]["freshness"], "stale")
        prior, = results[-1]["unresolved"]
        self.assertEqual(prior["generation"], "one")
        self.assertEqual((prior["analysis_gap"], prior["durable_gap"]), (3, 3))
        self.assertEqual(prior["pts_lag"], 3)
        self.assertEqual(prior["status_age"], 3)
        self.assertEqual(prior["reported_backlog"], 0)

    def test_stream_read_race_and_continuity(self):
        row = stream(100, updated_epoch=100.1)
        self.assertEqual(run_rows(row, kind="stream")[0]["freshness"], "fresh")
        row["s"]["updated_epoch"] = 100.11
        self.assertEqual(run_rows(row, kind="stream")[0]["freshness"], "future")
        for field in ("slot", "mono", "t"):
            rows = [stream(t) for t in range(100, 107)]
            rows[-1][field] += 1
            self.assertFalse(run_rows(*rows, kind="stream")[-1]["warning"])

    def test_stream_update_gap_and_clock_conflicts(self):
        rows = [stream(t) for t in range(100, 132)]
        for row in rows[2:-1]:
            row["s"] = rows[1]["s"]
        result = run_rows(*rows, kind="stream")[-1]
        self.assertEqual(result["step"], "update_gap")
        self.assertFalse(result["warning"])
        for epoch, step in ((101, "conflicting_update"), (100, "reversed_updated_epoch")):
            result = run_rows(stream(100), stream(101), stream(102, updated_epoch=epoch),
                              kind="stream")[-1]
            self.assertEqual(result["step"], step)
            self.assertIsNone(result["anchor_epoch"])

    def test_files_and_generations_do_not_share_warning_anchors(self):
        start = [poll(100), poll(105)]
        results = list(replay([observations("telemetry", start),
                               observations("telemetry", [poll(110), poll(115)])]))
        self.assertFalse(any(r["warning"] for r in results))
        result = run_rows(*start, poll(110, generation="two", last_sequence=5,
                                      durable_sequence=2))[-1]
        self.assertEqual(result["step"], "changed_generation")
        self.assertEqual(result["unresolved"][0]["last_sequence"], 105)
        self.assertEqual(result["durable_progress"], "unknown")
        self.assertIsNone(result["explicit_loss_deltas"])

    def test_invalid_or_incompatible_evidence_breaks_continuity(self):
        for middle in (
            {}, None, poll(110, last_sequence=105), poll(110, last_sequence=103),
            poll(110, updated_epoch=105), poll(110, updated_epoch=106.999),
            poll(110, updated_epoch=110.1), poll(110, model="different"),
            poll(110, generation="two"), poll(110, phase="recovering"),
            poll(110, runtime_ready=False), poll(110, integrity_ok=False),
            poll(110, detection_schedule_enabled=False), poll(110, phase="capture_paused"),
            poll(110, decision_settings_revision=2), poll(110, last_pts_seconds=1),
            poll(110, durable_sequence=80), poll(110, frame_epoch=111),
            poll(110, latency_seconds=math.inf), poll(110, backlog_frames=math.nan),
        ):
            with self.subTest(middle=middle):
                results = run_rows(poll(100), poll(105), middle, poll(115))
                self.assertFalse(any(x["warning"] for x in results))
        for t in (105, 104, 115):
            self.assertFalse(run_rows(poll(100), poll(105), poll(t))[-1]["warning"])

    def test_missing_nonfinite_and_wrong_types(self):
        for section, fields in (
            ("recognition", ("generation", "model", "updated_epoch", "last_sequence", "last_pts_seconds")),
            ("capture", ("captured_frames", "last_pts_seconds", "last_frame_epoch")),
        ):
            for field in fields:
                for value in (True, None, math.nan, math.inf, -math.inf):
                    with self.subTest(field=field, value=value):
                        bad = poll(110)
                        bad[section][field] = value
                        results = run_rows(poll(100), poll(105), bad, poll(115))
                        self.assertFalse(any(r["warning"] for r in results))
                        json.dumps(finite_json(results), allow_nan=False)

    def test_stale_capture_and_status(self):
        for section, field in (("capture", "last_frame_epoch"), ("recognition", "updated_epoch")):
            for age, expected in ((3, "fresh"), (3.01, "stale"), (-.01, "future")):
                row = poll(110)
                row[section][field] -= age
                m = run_rows(poll(100), poll(105, updated_epoch=102), row)[-1]
                self.assertEqual(m["freshness"], expected)
                self.assertEqual(m["warning"], expected == "fresh")

    def test_ack_and_capture_provenance(self):
        row = stream(100)
        row["ack"] = dict(generation="other", integrity_ok=True, last_sequence=90)
        result = list(replay([observations("check", {"rows": [row]})]))[0]
        self.assertFalse(result["ack_valid"])
        self.assertIsNone(result["durable_gap"])
        self.assertEqual(result["analysis_gap"], 100)
        row["ack"]["generation"] = "one"
        result = list(replay([observations("check", {"rows": [row]})]))[0]
        self.assertTrue(result["ack_valid"])
        self.assertEqual(result["durable_gap"], 110)
        row = poll(100)
        row["capture"]["generation"] = "other"
        result = run_rows(row)[0]
        for field in ("analysis_gap", "durable_gap", "pts_lag"):
            self.assertIsNone(result[field])
        self.assertIsNone(run_rows(poll(100, durable_generation="other"))[0]["durable_gap"])

    def test_schedule_and_confirmed_counters(self):
        a, b, c = poll(100), poll(105), poll(110)
        b["capture"]["inferred_missing_frames"] = 42
        c["capture"].update(device_dropped_frames=1, inferred_missing_frames=42)
        results = run_rows(a, b, c, poll(115, detection_schedule_enabled=False),
                           poll(120, phase="capture_paused"), poll(125, phase="recovering"))
        self.assertEqual(results[1]["explicit_loss_deltas"]["device_dropped_frames"], 0)
        self.assertEqual(results[2]["explicit_loss_deltas"]["device_dropped_frames"], 1)
        self.assertEqual([m["mode"] for m in results[3:]], ["schedule_disabled", "standby", "restart"])

    def test_elapsed_polls_logged_health_and_restart(self):
        doc = deployment(100, 105, 105, 105, 110)
        out = list(replay([observations("deployment", doc)]))
        self.assertEqual(out[0]["restart_position"], "reversed")
        self.assertEqual(out[-1]["freshness"], "logged")
        self.assertIsNone(out[-1]["status_age"])
        self.assertIsNone(out[-1]["epoch"])
        self.assertTrue(out[-1]["runtime"]["passed"])
        self.assertTrue(out[-1]["warning"])
        self.assertEqual(sum(x["step"] == "repeat" for x in out), 2)
        for field, value in (("healthy", False), ("elapsed_seconds", 40)):
            bad = copy.deepcopy(doc)
            bad["samples"][2][field] = value
            self.assertFalse(any(x["warning"] for x in replay([observations("deployment", bad)])))

    def test_rollover_without_terminal_receipts(self):
        live = dict(checked=125, capture="next", capture_index_age=.2, health_verified=True,
                    runtime=deployment(110)["samples"][0]["health"])
        live["runtime"].update(backlog_frames=400, latency_seconds=500)
        data = {"live": live}
        original = copy.deepcopy(data)

        def evaluate():
            return list(replay([observations("snapshot", data), observations("telemetry", [
                poll(130, generation="next", last_sequence=1, durable_sequence=0), {}])]))

        a, b, c = evaluate()
        self.assertEqual(evaluate(), [a, b, c])
        self.assertEqual(original, data)
        self.assertEqual(a["mode"], "draining")
        self.assertIsNone(a["pts_lag"])
        self.assertIsNone(a["analysis_gap"])
        self.assertEqual(a["unresolved"][0]["frame_latency"], 500)
        self.assertEqual(b["unresolved"], a["unresolved"])
        self.assertEqual(c["unresolved"][0]["generation"], "one")
        self.assertIsNone(b["anchor_epoch"])
        self.assertFalse(b["sequence_reversal"])
        live["checked"] = 140
        self.assertEqual(evaluate()[0]["freshness"], "stale")
        self.assertFalse(evaluate()[0]["unresolved"])


if __name__ == "__main__":
    unittest.main()
