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


class EvidenceTests(unittest.TestCase):
    def test_analysis_must_fit_all_known_capture_positions(self):
        for seq, pts in ((205, 40), (200, 40), (201, 100), (199, 101), (206, 104)):
            with self.subTest(seq=seq, pts=pts):
                results = run_rows(poll(100), poll(105),
                                   poll(110, last_sequence=seq, last_pts_seconds=pts),
                                   poll(115), poll(120), poll(125))
                conflict = results[2]
                self.assertFalse(conflict["warning"])
                self.assertEqual(conflict["step"], "inconsistent_native_pts")
                self.assertIsNone(conflict["anchor_epoch"])
                self.assertEqual(conflict["unresolved"][0]["last_sequence"], 105)
                self.assertEqual(results[3]["step"], "initial")
                self.assertTrue(results[-1]["warning"])

    def test_ack_must_fit_capture_analysis_and_prior_ack_history(self):
        def acknowledged(t, seq, pts):
            row = poll(t, last_sequence=t+100, last_pts_seconds=t)
            row["ack"] = dict(generation="one", integrity_ok=True,
                              last_sequence=seq, last_pts_seconds=pts)
            return row

        for seq, pts in ((100, 31), (104, 36), (200, 99), (201, 106)):
            with self.subTest(seq=seq, pts=pts):
                r = run_rows(poll(100), poll(105), acknowledged(110, seq, pts))[-1]
                self.assertEqual(r["step"], "inconsistent_native_pts")
                self.assertEqual(r["unresolved"][0]["last_sequence"], 105)
        first = acknowledged(100, 95, 25)
        # The new ack advances past the last one but contradicts the first
        # analysis position. Neither the conflict nor a failed poll erases it.
        rows = run_rows(first, acknowledged(105, 100, 30), {},
                        acknowledged(115, 200, 99), acknowledged(120, 200, 100))
        self.assertEqual(rows[-2]["unresolved"][0]["last_sequence"], 205)
        self.assertEqual(rows[-1]["step"], "initial")

    def test_ack_endpoint_survives_newer_checkpoints(self):
        # A later zero-deficit sample has no outstanding work to retain,
        # but its native positions still constrain independent review evidence.
        rows = [poll(100)]
        for t, seq, pts in ((105, 150, 75), (110, 160, 80)):
            row = poll(t, lag=0, last_sequence=t+100, durable_sequence=t+100, backlog_frames=0)
            row["ack"] = dict(generation="one", integrity_ok=True,
                              last_sequence=seq, last_pts_seconds=pts)
            rows.append(row)
        review = dict(generation="one", sequence=150, reviewed_epoch=130, cutoff_epoch=140)
        *_, bad, good = replay([observations("telemetry", rows),
                                observations("review", dict(review, pts_seconds=74)),
                                observations("review", dict(review, pts_seconds=75))])
        self.assertEqual(bad["step"], "inconsistent")
        self.assertIsNone(bad["progress_lower_bound"])
        self.assertEqual(good["progress_lower_bound"], 50)

    def test_review_pts_must_fit_generation_history_without_changing_it(self):
        review = dict(generation="one", reviewed_epoch=160, cutoff_epoch=170)
        cases = [(200, 99, None), (201, 100, None), (199, 101, None),
                 (205, 104, None), (206, 105, None), (200, 100, 95),
                 (201, 102, 96), (205, 105, 100), (206, 106, 101)]
        intervals = [observations("telemetry", [poll(100), poll(105), {"unavailable": "offline"}])]
        intervals.extend(observations("review", dict(review, sequence=seq, pts_seconds=pts))
                         for seq, pts, _ in cases)
        results = list(replay(intervals))
        for result, (_, _, expected) in zip(results[3:], cases):
            self.assertEqual(result["progress_lower_bound"], expected)
            self.assertEqual(result["unresolved"], results[2]["unresolved"])

    def test_generation_checks_span_collectors_and_models(self):
        for kind, bad in (("stream", stream(110, analyzed_frames=105)),
                          ("telemetry", poll(110, model="other", analyzed_frames=105)),
                          ("stream", stream(110, model="other", analyzed_frames=205,
                                            last_sequence=205)),
                          ("stream", stream(110, analyzed_frames=110, durable_sequence=89))):
            with self.subTest(kind=kind, bad=bad):
                start = [poll(t, analyzed_frames=t) for t in (100, 105)]
                results = list(replay([observations("telemetry", start),
                                       observations(kind, [bad]),
                                       observations("telemetry", {"unavailable": "offline"})]))
                self.assertFalse(results[2]["warning"])
                self.assertEqual(results[-1]["unresolved"][0]["last_sequence"], 105)

    def test_sparse_projection_preserves_richer_counter_baseline(self):
        first = stream(100, analyzed_frames=100, run_frames=50, frame_epoch=30)
        middle = poll(105, model="other", analyzed_frames=105)
        bad = stream(110, model="other", analyzed_frames=110, run_frames=50, frame_epoch=40)
        good = stream(111, model="other", analyzed_frames=111, run_frames=61, frame_epoch=41)
        results = list(replay([observations("stream", [first]),
                               observations("telemetry", [middle]),
                               observations("stream", [bad, good])]))
        self.assertEqual([r["step"] for r in results],
                         ["initial", "initial", "inconsistent_run_frames", "initial"])
        self.assertEqual(results[2]["unresolved"][0]["last_sequence"], 105)

    def test_restart_rebases_only_run_frames_and_requires_new_votes(self):
        def sample(t, run):
            return poll(t, run_frames=run, analyzed_frames=t)

        rows = [sample(100, 90), sample(105, 95), poll(110, phase="recovering", run_frames=0)]
        rows.extend(sample(t, t-110) for t in range(115, 155, 5))
        results = run_rows(*rows, sample(155, 40), poll(160, generation="two"))
        self.assertEqual(results[2]["unresolved"][0]["last_sequence"], 105)
        self.assertEqual([r["step"] for r in results[3:-2]], ["initial"] + ["advance"] * 7)
        self.assertEqual([r["warning"] for r in results[3:-2]], [False, False] + [True] * 6)
        self.assertEqual(results[-2]["step"], "inconsistent_run_frames")
        self.assertEqual(results[-1]["unresolved"][0]["last_sequence"], 150)

    def test_restart_cannot_erase_generation_evidence(self):
        start = poll(105, run_frames=95, analyzed_frames=105)
        restart = poll(110, phase="recovering")
        for changes in (dict(analyzed_frames=105), dict(durable_sequence=89),
                        dict(last_sequence=205, analyzed_frames=205), dict(last_pts_seconds=35)):
            bad = poll(115, run_frames=5, analyzed_frames=115)
            bad["recognition"].update(changes)
            results = run_rows(start, restart, bad, poll(120, generation="two"))
            self.assertEqual(results[-1]["unresolved"][0]["last_sequence"], 105)
        for interruption in ({"unavailable": "offline"}, poll(110, phase="capture_paused"),
                             poll(110, phase="recovering", updated_epoch=106),
                             poll(110, phase="recovering", error="unavailable"),
                             poll(110, phase="recovering", generation="two")):
            r = run_rows(start, interruption, poll(115, run_frames=5, analyzed_frames=115))[-1]
            self.assertEqual(r["step"], "inconsistent_run_frames")

    def test_counter_conflicts_cannot_vote_or_replace_evidence(self):
        for key in ("analyzed_frames", "run_frames"):
            for value in (None, False, 104, 105, 107, math.nan, math.inf, "missing"):
                with self.subTest(key=key, value=value):
                    rows = [poll(t, **{key: t}) for t in (100, 105, 110, 115, 120, 125)]
                    if value == "missing":
                        del rows[2]["recognition"][key]
                    else:
                        rows[2]["recognition"][key] = value
                    results = run_rows(*rows)
                    self.assertEqual([r["warning"] for r in results], [False] * 5 + [True])
                    self.assertIsNone(results[2]["anchor_epoch"])
                    self.assertEqual(results[2]["unresolved"][0]["last_sequence"], 105)

    def test_movement_must_agree_in_both_directions(self):
        for section, changes in (
            ("capture", dict(captured_frames=206)),
            ("capture", dict(last_frame_epoch=105)),
            ("capture", dict(last_pts_seconds=105)),
            ("capture", dict(captured_frames=206, last_frame_epoch=105)),
            ("recognition", dict(last_sequence=105)),
            ("recognition", dict(last_sequence=105, last_pts_seconds=35)),
            ("recognition", dict(last_pts_seconds=35)),
            ("recognition", dict(frame_epoch=35)),
        ):
            with self.subTest(changes=changes):
                rows = [poll(t, analyzed_frames=t, frame_epoch=t-70) for t in (100, 105, 110)]
                rows[-1][section].update(changes)
                result = run_rows(*rows, poll(115, generation="two"))
                self.assertFalse(result[2]["warning"])
                self.assertIsNone(result[2]["anchor_epoch"])
                self.assertEqual(result[3]["unresolved"][0]["last_sequence"], 105)

    def test_zero_gap_requires_matching_pts(self):
        for lag, gap in ((70, 0), (0, 1), (0, 0)):
            rows = [poll(t, lag, last_sequence=t+100-gap, backlog_frames=0) for t in (100, 105, 110)]
            results = run_rows(*rows)
            self.assertFalse(any(r["warning"] for r in results))
            self.assertEqual(results[-1]["step"], "advance" if not lag and not gap else "inconsistent")

    def test_disabled_and_fresh_repeat_survive_interruption(self):
        start = stream(100, last_sequence=200, durable_sequence=200, backlog_frames=0,
                       last_pts_seconds=100, detection_schedule_enabled=False)
        disabled = stream(101, last_sequence=200, durable_sequence=200, backlog_frames=0,
                          last_pts_seconds=100, detection_schedule_enabled=False)
        repeat = stream(102)
        repeat["s"] = disabled["s"]
        stale = stream(106)
        stale["s"] = disabled["s"]
        for n, rows in enumerate(([start, disabled], [start, disabled, repeat]), 1):
            results = list(replay([observations("stream", rows + [stale]),
                                   observations("telemetry", {"unavailable": "timeout", "epoch": 110}),
                                   observations("telemetry", [poll(115, generation="two")])]))
            self.assertFalse(any(r["warning"] for r in results))
            self.assertEqual(len(results), len(rows)+3)
            self.assertEqual(results[-2]["acquisition"], "unavailable")
            self.assertEqual(results[-2]["epoch"], 110)
            for r in results[-3:]:
                old, = r["unresolved"]
                self.assertEqual((old["analysis_gap"], old["durable_gap"]), (n, n))
                self.assertEqual(old["epoch"], 100+n)

    def test_outage_breaks_votes_but_does_not_hide_conflict(self):
        rows = [poll(t, analyzed_frames=t) for t in (100, 105, 110, 115, 120)]
        rows[2]["recognition"].pop("analyzed_frames")
        results = run_rows(*rows[:2], {"unavailable": "offline"}, *rows[2:])
        self.assertFalse(any(r["warning"] for r in results))
        for r in results[2:4]:
            self.assertEqual(r["unresolved"][0]["last_sequence"], 105)
        self.assertEqual(results[4]["step"], "initial")

    def test_acknowledgements_do_not_override_watermarks(self):
        good = dict(generation="one", integrity_ok=True, last_sequence=90, last_pts_seconds=20)
        for change in (dict(integrity_ok=False), dict(generation="two"), dict(last_sequence=True),
                       dict(last_sequence=120), dict(last_pts_seconds=math.nan),
                       dict(last_sequence=91), dict(last_sequence=89), dict(last_pts_seconds=40)):
            rows = [poll(t) for t in (100, 105, 110)]
            rows[1]["ack"] = good
            rows[2]["ack"] = dict(good, **change)
            result = run_rows(*rows)[-1]
            self.assertFalse(result["warning"])
            self.assertEqual(result["unresolved"][0]["durable_gap"], 115)

    def test_missing_watermarks_break_continuity(self):
        for key in ("ack", "durable_sequence"):
            rows = [poll(t) for t in (100, 105, 110)]
            if key == "ack":
                rows[1]["ack"] = dict(generation="one", integrity_ok=True, last_sequence=90)
            else:
                del rows[-1]["recognition"][key]
            result = run_rows(*rows)[-1]
            self.assertIsNone(result["anchor_epoch"])
            self.assertEqual(result["unresolved"][0]["last_sequence"], 105)

    def test_later_projection_cannot_replace_stronger_or_conflicting_evidence(self):
        report = deployment(110)
        report["samples"][0]["health"]["backlog_frames"] = 4
        for middle in (observations("deployment", report),
                       observations("stream", [stream(110, durable_sequence=80)]),
                       observations("stream", [stream(110, last_pts_seconds=30)])):
            a, b, c = replay([observations("telemetry", [poll(105)]), middle,
                              observations("telemetry", {"unavailable": "offline"})])
            self.assertFalse(b["warning"])
            prior, = c["unresolved"]
            self.assertEqual(prior["last_sequence"], a["last_sequence"])
            self.assertEqual(prior["durable_gap"], a["durable_gap"])

    def test_independent_plateaus(self):
        same = poll(110, last_sequence=105, last_pts_seconds=35, durable_sequence=100)
        result = run_rows(poll(100), poll(105), same)[-1]
        self.assertEqual(result["step"], "stationary")
        self.assertEqual(result["durable_progress"], "advanced")
        self.assertIsNone(result["anchor_epoch"])
        rows = [stream(t) for t in range(100, 107)]
        rows[-1]["h"] = rows[-2]["h"]
        results = run_rows(*rows, stream(107, generation="two"), kind="stream")
        self.assertEqual(results[-2]["step"], "capture_plateau")
        self.assertFalse(results[-2]["warning"])
        self.assertEqual(results[-1]["unresolved"][0]["analysis_gap"], 99)

    def test_review_bounds_are_not_receipts(self):
        review = dict(generation="one", sequence=125, reviewed_epoch=160,
                      captured_epoch=50, pts_seconds=55, cutoff_epoch=170)
        for change in ({}, dict(generation="new"), dict(sequence=100), dict(reviewed_epoch=99),
                       dict(pts_seconds=29), dict(reviewed_epoch=170), dict(sequence=math.inf),
                       dict(captured_epoch=180), dict(reviewed_epoch=math.nan)):
            with self.subTest(change=change):
                _, result, outage = replay([observations("telemetry", [poll(100)]),
                                            observations("review", dict(review, **change)),
                                            observations("telemetry", {"unavailable": "offline"})])
                self.assertEqual(result["progress_lower_bound"], None if change else 25)
                self.assertFalse(result["warning"])
                self.assertEqual(result["unresolved"], outage["unresolved"])
                self.assertEqual(outage["unresolved"][0]["durable_gap"], 110)

    def test_snapshot_age_uses_cutoff_not_later_check(self):
        for snapshot, age in ((80, 20), (100, None), (105, None), (130, None), (0, None)):
            data = dict(snapshot_epoch=snapshot, checked_epoch=120, cutoff_epoch=100)
            result, = replay([observations("sync", data)])
            self.assertEqual(result["snapshot_age_at_cutoff"], age)
            self.assertFalse(result["check_in_window"])
            self.assertFalse(result["warning"])


if __name__ == "__main__":
    unittest.main()
