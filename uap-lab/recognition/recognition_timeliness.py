"""Offline recognition timing. Emit one JSON line per observation, in input order.

Usage: python recognition_timeliness.py stream=samples.jsonl telemetry=polls.json
Other inputs are check= (rows), deployment= (samples), snapshot= (live).
review= accepts an object with generation, sequence, reviewed_epoch and
cutoff_epoch (optional pts_seconds and captured_epoch). sync= accepts
snapshot_epoch, checked_epoch and cutoff_epoch. Cutoffs are exclusive.
These separate observations never vote, change a watermark or clear work.
Only select stream/check/telemetry for collectors that read capture health from
the recognition generation's directory. This pairing does not establish which
generation is currently recording. Files are independent sampling intervals.

Warning requires >60s on two fresh advances at least 5s apart by update
epoch. A 30s gap between updates starts a new comparison. The runtime
object preserves reported decisions and separately shows raw sequence
movement within a model and generation. Missing readiness stays null.
Unresolved entries are historical observations, never current queue sizes.
Warnings describe source delay, never qualification, delivery or data loss.
"""

import argparse
from bisect import bisect_left
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys


# The paired collector tolerates a small read race. The five-second telemetry
# projection samples after reading both files. Apply the same conservative
# three-second ceiling there. Deployment health uses its own logged decision.
BOUNDS = {
    "stream": "[-0.1,3]s both clocks, consecutive one-second slots",
    "check": "[0,3]s both clocks, 0.5-1.5s polls",
    "telemetry": "[0,3]s both clocks, 4-6s polls",
    "snapshot": "[0,30)s status and capture index",
    "deployment": "logged healthy ([0,30)s status), polls <30s apart",
}
MAX_UPDATE_GAP = 30


def number(x):
    return type(x) in (int, float) and abs(x) <= sys.float_info.max


def count(x):
    return type(x) is int and x >= 0


def identifier(x):
    return isinstance(x, str) and bool(x.strip())


def mapping(x):
    return x if isinstance(x, dict) else {}


@dataclass(frozen=True)
class Observation:
    kind: str
    poll: float  # elapsed seconds for deployment, otherwise sample epoch
    status: dict
    capture: dict
    raw: dict
    recorded: dict

    @property
    def paired(self):
        return self.kind in ("stream", "check", "telemetry")


def observations(kind, data):
    """Adapt frozen collector formats without sorting, filling gaps or polling."""
    if kind in ("review", "sync"):
        yield Observation(kind, None, {}, {}, mapping(data), {})
    elif kind == "telemetry" and isinstance(data, dict):
        if "unavailable" not in data:
            raise ValueError("expected telemetry array or unavailable object")
        yield Observation(kind, data.get("epoch"), {}, {}, data, {})
    elif kind == "deployment":
        samples = data["samples"]
        for i, sample in enumerate(samples):
            r = mapping(sample)
            recorded = {k: r.get(k) for k in ("healthy", "progress_age_seconds",
                                              "reason", "latency_limit_seconds")}
            recorded["version"] = data["version"]
            if i == len(samples) - 1:
                recorded["passed"] = data.get("passed")
            if i == 0:
                recorded["baseline_health"] = data.get("baseline_health")
            yield Observation(kind, r.get("elapsed_seconds"), mapping(r.get("health")),
                              {}, r, recorded)
    elif kind == "snapshot":
        r = mapping(data["live"])
        yield Observation(kind, r.get("checked"), mapping(r.get("runtime")),
                          {"generation": r.get("capture")}, r,
                          {"health_verified": r.get("health_verified")})
    elif kind in ("stream", "check", "telemetry"):
        t, s, h = ("epoch", "recognition", "capture") if kind == "telemetry" else ("t", "s", "h")
        for row in data["rows"] if kind == "check" else data:
            r = mapping(row)
            status = mapping(r.get(s))
            capture = mapping(r.get(h)).copy()
            capture.setdefault("generation", status.get("generation"))
            yield Observation(kind, r.get(t), status, capture, r, {})
    else:
        raise ValueError("unknown collector")


def freshness(row):
    s, h = row.status, row.capture
    updated = s.get("updated_epoch")
    if not number(updated) or not number(row.poll) or min(updated, row.poll) < 0:
        return "unknown", None, None
    if row.kind == "deployment":
        # No absolute poll epoch. A rejection can have many causes.
        logged = row.recorded["healthy"] is True and s.get("model") == row.recorded["version"]
        return ("logged" if logged else "unknown"), None, None
    age = row.poll - updated
    if row.paired:
        end = h.get("last_frame_epoch")
        capture_age = row.poll - end if number(end) else None
    else:
        capture_age = row.raw.get("capture_index_age")
    if not number(capture_age):
        return "unknown", age, None
    if min(age, capture_age) < (-0.1 if row.kind == "stream" else 0):
        return "future", age, capture_age
    oldest = max(age, capture_age)
    stale = oldest > 3 if row.paired else oldest >= 30
    return ("stale" if stale else "fresh"), age, capture_age


def valid_ack(raw, status):
    if raw in (None, {}):
        return None
    ack = mapping(raw)
    seq, end = ack.get("last_sequence"), status.get("last_sequence")
    if not (identifier(status.get("generation")) and ack.get("generation") == status["generation"]
            and ack.get("integrity_ok") is True and count(seq) and count(end) and seq <= end):
        return False
    if "last_pts_seconds" in ack:
        pts, analyzed = ack["last_pts_seconds"], status.get("last_pts_seconds")
        return (number(pts) and number(analyzed) and pts <= analyzed
                and (seq == end) == (pts == analyzed))
    return True


def measure(row):
    s, h = row.status, row.capture
    g, cg = s.get("generation"), h.get("generation")
    seq, frames = s.get("last_sequence"), h.get("captured_frames")
    durable, pts = s.get("durable_sequence"), h.get("last_pts_seconds")
    latency, analyzed = s.get("latency_seconds"), s.get("last_pts_seconds")
    ack = mapping(row.raw.get("ack"))
    same = identifier(g) and g == cg
    end = frames - 1 if same and count(frames) and frames else None
    ack_ok = valid_ack(row.raw.get("ack"), s)
    durable_ok = (identifier(g) and ack_ok is not False and count(durable)
                  and s.get("durable_generation", g) == g)
    fresh, age, capture_age = freshness(row)
    schedule = s.get("detection_schedule_enabled")
    if s.get("phase") == "capture_paused":
        mode = "standby"
    elif s.get("phase") == "recovering":
        mode = "restart"
    elif row.kind == "snapshot" and identifier(cg) and identifier(g) and not same:
        mode = "draining"
    elif schedule is False:
        mode = "schedule_disabled"
    elif schedule is True and row.paired and same:
        mode = "active"
    else:
        mode = "unknown"
    return dict(
        kind=row.kind, epoch=None if row.kind == "deployment" else row.poll,
        elapsed_seconds=row.poll if row.kind == "deployment" else None,
        slot=row.raw.get("slot"), mono=row.raw.get("mono"), updated_epoch=s.get("updated_epoch"),
        generation=g, capture_generation=cg, model=s.get("model"), phase=s.get("phase"),
        schedule=schedule, mode=mode, freshness=fresh, bounds=BOUNDS[row.kind],
        status_age=age, capture_age=capture_age, last_sequence=seq,
        frame_epoch=s.get("frame_epoch"), capture_frame_epoch=h.get("last_frame_epoch"),
        capture_sequence=end, capture_pts=pts, analysis_pts=analyzed,
        analysis_gap=end - seq if end is not None and count(seq) else None,
        durable_sequence=durable if durable_ok else None,
        durable_gap=end - durable if end is not None and durable_ok else None,
        analysis_to_durable=seq - durable if durable_ok and count(seq) else None,
        ack=ack, ack_valid=ack_ok,
        pts_lag=pts - analyzed if same and number(pts) and number(analyzed) else None,
        frame_latency=latency if number(latency) and latency >= 0 else None,
        reported_backlog=s.get("backlog_frames"),
        capture_counters={k: h.get(k) for k in ("device_dropped_frames", "overwritten_frames",
                                               "timestamp_gap_count", "inferred_missing_frames")},
        reported_missing=s.get("missing_frames"), integrity_ok=s.get("integrity_ok"),
        runtime=dict(row.recorded, ready=s.get("runtime_ready"), error=s.get("error")),
    )


def invalid(row, m):
    """Check a single measurement independently of voting and poll spacing."""
    s = row.status
    if not all(identifier(m[k]) for k in ("generation", "model")) or not count(m["last_sequence"]):
        return "incomplete"
    if m["mode"] in ("standby", "restart"):
        return m["mode"]
    if (row.raw.get("error") or s.get("error") or s.get("phase") != "shadow_analysis"
            or ("runtime_ready" in s and s["runtime_ready"] is not True)
            or ("integrity_ok" in s and s["integrity_ok"] is not True)):
        return "unavailable"
    # The telemetry projection omits readiness. Its lag is still measurable.
    if row.kind != "telemetry" and "runtime_ready" not in s:
        return "incomplete"
    if (("backlog_frames" in s and not count(m["reported_backlog"]))
            or ("latency_seconds" in s and m["frame_latency"] is None)
            or any(k in s and not count(s[k]) for k in ("analyzed_frames", "run_frames"))
            or ("last_pts_seconds" in s and not number(m["analysis_pts"]))):
        return "incomplete"
    if m["ack_valid"] is False:
        return "generation_or_ack"
    if s.get("durable_sequence") is not None and (
            m["durable_sequence"] is None or m["durable_sequence"] > m["last_sequence"]):
        return "inconsistent"
    if "frame_epoch" in s and (not number(m["frame_epoch"]) or not number(m["updated_epoch"])
                               or m["frame_epoch"] > m["updated_epoch"]):
        return "invalid_frame_time"
    if row.kind == "stream" and not (count(m["slot"]) and number(m["mono"])):
        return "incomplete"
    if row.paired:
        if m["generation"] != m["capture_generation"]:
            return "generation_or_ack"
        if (m["mode"] not in ("active", "schedule_disabled") or m["integrity_ok"] is not True
                or not number(m["pts_lag"]) or m["analysis_gap"] is None):
            return "incomplete"
        if (min(m["pts_lag"], m["analysis_gap"]) < 0
                or (m["analysis_gap"] == 0) != (m["pts_lag"] == 0)):
            return "inconsistent"
    elif m["frame_latency"] is None:
        return "incomplete"
    elif row.kind == "snapshot":
        if not identifier(m["capture_generation"]) or row.raw.get("model", m["model"]) != m["model"]:
            return "incomplete"
    if m["freshness"] in ("future", "unknown"):
        return m["freshness"]
    return None


def continuous(a, b):
    if a.kind != b.kind:
        return False
    dt = b.poll - a.poll
    if b.kind == "stream":
        if b.raw["slot"] != a.raw["slot"] + 1 or abs(dt - (b.raw["mono"] - a.raw["mono"])) > .25:
            return False
    if b.kind == "telemetry":
        return 4 <= dt <= 6
    if b.kind in ("check", "stream"):
        return .5 <= dt <= 1.5
    return 0 < dt < MAX_UPDATE_GAP


def timestamp_conflict(old, new, steps):
    """Sequence and source time must advance together or both stay fixed."""
    return not number(new) or new < old or (new == old) != (steps == 0)


def incompatible(a, b, restart_epoch):
    """Validate common fields against a supported sample of this generation.

    Analysis counters count frames, not proposals. Within a run each native
    sequence step consumes one frame. Capture and durable writes have their
    own rates, so neither delta should be equated with analysis progress.
    """
    old, new = a.status, b.status
    if "deployment" not in (a.kind, b.kind) and b.poll < a.poll:
        return "reversed_poll"
    if new["updated_epoch"] < old["updated_epoch"]:
        return "reversed_updated_epoch"
    if new["updated_epoch"] == old["updated_epoch"]:
        if a.kind == b.kind and new != old:
            return "conflicting_update"
        if any(new[k] != old[k] for k in new.keys() & old.keys()):
            return "conflicting_update"
    delta = new["last_sequence"] - old["last_sequence"]
    if delta < 0:
        return "reversed_last_sequence"
    # A field disappearing from the same projection is a conflict. Across
    # projections, require only fields the new collector actually supplies.
    def comparable(key):
        if key not in old:
            return False
        if key in new or a.kind == b.kind:
            return True
        if b.kind == "telemetry":
            return key in ("analyzed_frames", "last_pts_seconds", "durable_sequence")
        return b.kind in ("stream", "check")

    for key in ("run_frames", "analyzed_frames"):
        if not comparable(key):
            continue
        if key not in new:
            return "inconsistent_" + key
        if key == "run_frames" and restart_epoch is not None and old["updated_epoch"] < restart_epoch:
            continue
        if new[key] - old[key] != delta:
            return "inconsistent_" + key
    for key in ("last_pts_seconds", "frame_epoch"):
        if comparable(key) and timestamp_conflict(old[key], new.get(key), delta):
            return "inconsistent_" + key
    if comparable("durable_sequence") and count(old["durable_sequence"]) and (
            not count(new.get("durable_sequence")) or new["durable_sequence"] < old["durable_sequence"]):
        return "invalid_durable_sequence"
    first, last = mapping(a.raw.get("ack")), mapping(b.raw.get("ack"))
    if first and (last or a.kind == b.kind or b.kind == "check"):
        if not last:
            return "missing_ack"
        advance = last["last_sequence"] - first["last_sequence"]
        p, q = first.get("last_pts_seconds"), last.get("last_pts_seconds")
        if advance < 0 or (number(p) and timestamp_conflict(p, q, advance)):
            return "invalid_ack_progress"
    if a.paired and b.paired:
        before, after = a.capture, b.capture
        frames = after["captured_frames"] - before["captured_frames"]
        if frames < 0:
            return "inconsistent_captured_frames"
        for key in ("last_pts_seconds", "last_frame_epoch"):
            if timestamp_conflict(before[key], after[key], frames):
                return "inconsistent_capture_" + key
        for key in ("device_dropped_frames", "overwritten_frames"):
            if count(before.get(key)) and (not count(after.get(key)) or after[key] < before[key]):
                return "invalid_" + key
    return None


class GenerationEvidence:
    """Preserve comparable fields and native positions across projections."""

    def __init__(self):
        self.references = {}
        self.points = []
        self.restart_epoch = None

    def note_restart(self, row, m):
        # A recovery status is a run boundary, never a progress measurement.
        if (row.raw.get("error") or row.status.get("error") or m["ack_valid"] is False
                or m["integrity_ok"] is False
                or (row.paired and m["capture_generation"] != m["generation"])):
            return
        epoch = m["updated_epoch"]
        if (m["freshness"] in ("fresh", "logged")
                and (self.restart_epoch is None or epoch > self.restart_epoch)
                and all(epoch > r.status["updated_epoch"] for r in self.references.values())):
            self.restart_epoch = epoch

    def fits(self, seq, pts):
        # Native PTS is strictly ordered by sequence. Check both neighbours
        # because analysis and acknowledgements may trail capture by many polls.
        i = bisect_left(self.points, (seq,))
        if i < len(self.points) and self.points[i][0] == seq:
            return self.points[i][1] == pts
        return ((i == 0 or self.points[i - 1][1] < pts)
                and (i == len(self.points) or pts < self.points[i][1]))

    def observe(self, row, m, previous):
        if self.restart_epoch is not None and m["updated_epoch"] <= self.restart_epoch:
            return "before_restart"
        # Keep the last reference from each projection, but check against
        # all of them. A sparse projection cannot erase a richer baseline.
        for reference in self.references.values():
            reason = incompatible(reference, row, self.restart_epoch)
            if reason:
                return reason
        if (previous and previous.status["generation"] == m["generation"]
                and previous is not self.references.get(previous.kind)):
            # A stale repeat may bridge polls but cannot refresh evidence.
            reason = incompatible(previous, row, self.restart_epoch)
            if reason:
                return reason
        ack = m["ack"]
        endpoints = [(m["last_sequence"], m["analysis_pts"]),
                     (m["capture_sequence"], m["capture_pts"]),
                     (ack.get("last_sequence"), ack.get("last_pts_seconds"))]
        points = [(seq, pts) for seq, pts in endpoints if count(seq) and number(pts)]
        if not all(self.fits(seq, pts) for seq, pts in points):
            return "inconsistent_native_pts"
        # Single-row validation already checked these endpoints against each
        # other. Commit them together only after all historical checks pass.
        if m["freshness"] in ("fresh", "logged"):
            self.references[row.kind] = row
            for point in points:
                i = bisect_left(self.points, point)
                if i == len(self.points) or self.points[i] != point:
                    self.points.insert(i, point)
        return None


def transition(a, b):
    """Compare only within the same run and measurement basis."""
    if not continuous(a, b):
        return "gap"
    for key in ("generation", "model", "phase", "detection_schedule_enabled", "decision_lane",
                "pipeline_version", "decision_settings_revision", "detection_settings_revision",
                "coverage_first_sequence"):
        if a.status.get(key) != b.status.get(key):
            return "changed_" + key
    for key in ("generation", "first_frame_epoch", "requested_fps"):
        if a.capture.get(key) != b.capture.get(key):
            return "changed_capture_" + key
    if b.status["updated_epoch"] == a.status["updated_epoch"]:
        return "repeat"
    if b.status["updated_epoch"] - a.status["updated_epoch"] >= MAX_UPDATE_GAP:
        return "update_gap"
    # A coherent plateau is a usable endpoint, but has no fresh capture
    # movement to corroborate an advancing recognition update.
    if b.paired and a.capture["captured_frames"] == b.capture["captured_frames"]:
        return "capture_plateau"
    return "advance" if b.status["last_sequence"] > a.status["last_sequence"] else "stationary"


def progress(previous, current, key):
    if (not previous or not identifier(current["generation"])
            or previous.get("generation") != current["generation"]):
        return "unknown"
    a, b = previous.get(key), current[key]
    if not count(a) or not count(b):
        return "unknown"
    return "advanced" if b > a else "plateau" if b == a else "reversed"


def capture_losses(a, b):
    """Only device reports and overwrites are direct evidence. Never sum them."""
    if (not a or not identifier(b["capture_generation"])
            or a["capture_generation"] != b["capture_generation"]
            or not number(a["capture_frame_epoch"]) or not number(b["capture_frame_epoch"])
            or b["capture_frame_epoch"] <= a["capture_frame_epoch"]):
        return None
    changes = {}
    for key in ("device_dropped_frames", "overwritten_frames"):
        old, new = a["capture_counters"][key], b["capture_counters"][key]
        if count(old) and count(new) and new >= old:
            changes[key] = new - old
    return changes or None


def warning_step(previous, row, m, anchor, reason):
    """Only eligible updates can start or confirm a warning."""
    if reason:
        return reason, None, None
    if m["mode"] == "schedule_disabled":
        return "schedule_disabled", None, None
    step = transition(previous, row) if previous else "initial"
    if m["freshness"] == "stale":
        if not (step == "repeat" and row.paired and m["capture_age"] <= 3
                and m["status_age"] < MAX_UPDATE_GAP):
            return "stale", None, None
    if step == "repeat":
        return step, row, anchor
    lag = m["pts_lag"] if row.paired else m["frame_latency"]
    if step != "advance" or lag <= 60:
        return step, row, None
    return step, row, m["updated_epoch"] if anchor is None else anchor


def review_progress(raw, pending, supported):
    """A reviewed position bounds subsequent progress, never durable completion."""
    g, seq = raw.get("generation"), raw.get("sequence")
    reviewed, cutoff = raw.get("reviewed_epoch"), raw.get("cutoff_epoch")
    source, pts = raw.get("captured_epoch"), raw.get("pts_seconds")
    result = dict(generation=g, sequence=seq, reviewed_epoch=reviewed, captured_epoch=source,
                  pts_seconds=pts, cutoff_epoch=cutoff, baseline_sequence=None,
                  progress_lower_bound=None, step="incomplete")
    if not (identifier(g) and count(seq) and number(reviewed) and number(cutoff)
            and 0 <= reviewed and 0 <= cutoff
            and ("captured_epoch" not in raw or (number(source) and 0 <= source <= reviewed))
            and ("pts_seconds" not in raw or number(pts))):
        return result
    if reviewed >= cutoff:
        return dict(result, step="outside_window")
    if g not in pending:
        return dict(result, step="unmatched")
    prior = pending[g]
    start = prior["last_sequence"]
    result["baseline_sequence"] = start
    if reviewed <= max(prior["updated_epoch"], prior["epoch"] or 0) or seq <= start:
        return dict(result, step="no_advancement")
    if pts is not None and not supported[g].fits(seq, pts):
        return dict(result, step="inconsistent")
    return dict(result, step="review_advance", progress_lower_bound=seq - start)


def synchronization(raw):
    snapshot, checked, cutoff = (raw.get(k) for k in ("snapshot_epoch", "checked_epoch", "cutoff_epoch"))
    result = dict(snapshot_epoch=snapshot, checked_epoch=checked, cutoff_epoch=cutoff,
                  snapshot_age_at_cutoff=None, check_in_window=None, step="incomplete")
    if not all(number(t) and t > 0 for t in (snapshot, checked, cutoff)) or snapshot > checked:
        return result
    result["check_in_window"] = checked < cutoff
    if snapshot >= cutoff:
        return dict(result, step="outside_window")
    return dict(result, step="snapshot_age", snapshot_age_at_cutoff=cutoff - snapshot)


def retain(pending, m):
    """Keep historical deficits. A different measurement basis cannot clear one."""
    if not any(count(n) and n > 0 for n in (
            m["analysis_gap"], m["durable_gap"], m["reported_backlog"])):
        return
    g = m["generation"]
    old = pending.get(g)
    if old:
        # Intervals can have different projections. A newer backlog-only
        # report cannot supersede independently measured sequence deficits.
        for key in ("updated_epoch", "last_sequence", "capture_sequence", "durable_sequence"):
            if old[key] is not None and (m[key] is None or m[key] < old[key]):
                return
        if old["capture_sequence"] is not None:
            for position, pts in (("capture_sequence", "capture_pts"), ("last_sequence", "analysis_pts")):
                if timestamp_conflict(old[pts], m[pts], m[position] - old[position]):
                    return
    pending[g] = {k: m[k] for k in (
        "generation", "model", "epoch", "updated_epoch", "last_sequence", "reported_backlog",
        "capture_frame_epoch", "capture_sequence", "capture_pts", "durable_sequence",
        "analysis_gap", "durable_gap", "analysis_pts", "pts_lag", "frame_latency", "status_age")}


def replay(intervals):
    """Pure ordered replay. Keep last evidence of outstanding work across files.

    A first sample establishes position. Only advancing updates can start or
    confirm a warning. An unchanged status can age out between updates while
    capture is still sampled continuously. Such polls cannot vote or refresh
    the anchor. A stale *new* status or stale capture breaks the interval.
    """
    pending = {}
    supported = {}
    for index, rows in enumerate(intervals):
        previous = prior = anchor = None
        for offset, row in enumerate(rows):
            if row.kind in ("review", "sync") or "unavailable" in row.raw:
                if row.kind == "review":
                    event = review_progress(row.raw, pending, supported)
                elif row.kind == "sync":
                    event = synchronization(row.raw)
                else:
                    event = dict(step="unavailable", acquisition="unavailable",
                                 reason=row.raw["unavailable"], epoch=row.poll)
                yield dict(event, kind=row.kind, interval=index, offset=offset,
                           warning=False, anchor_epoch=None, unresolved=[dict(v) for v in pending.values()])
                previous = prior = anchor = None
                restart = {}
                continue
            m = measure(row)
            g = m["generation"]
            m.update(interval=index, offset=offset)
            m["runtime"]["progress"] = progress(prior, m, "last_sequence") if (
                prior and prior["model"] == m["model"]) else "unknown"
            m["durable_progress"] = progress(prior, m, "durable_sequence")
            m["explicit_loss_deltas"] = capture_losses(prior, m)
            if offset == 0:
                restart = mapping(m["runtime"].get("baseline_health"))
            m["sequence_reversal"] = progress(prior or restart, m, "last_sequence") == "reversed"
            m["restart_position"] = progress(restart, m, "last_sequence")
            prior = m
            reason = invalid(row, m)
            if reason == "restart" and g in supported:
                supported[g].note_restart(row, m)
            if not reason:
                if g not in supported:
                    supported[g] = GenerationEvidence()
                reason = supported[g].observe(row, m, previous)
                if not reason and m["freshness"] in ("fresh", "logged"):
                    retain(pending, m)
            step, previous, anchor = warning_step(previous, row, m, anchor, reason)
            m["step"] = step
            m["lag_basis"] = "native_pts" if row.paired else "received_frame_latency"
            m["anchor_epoch"] = anchor
            m["warning"] = step == "advance" and anchor is not None and m["updated_epoch"] - anchor >= 5
            # No terminal receipts in these projections. Never extrapolate an
            # oldest pending frame, infer clearance or age it on a new clock.
            m["unresolved"] = [dict(v) for k, v in pending.items()
                               if k != g or m["mode"] == "draining" or reason or m["freshness"] == "stale"]
            yield m


def read_input(spec):
    kind, _, filename = spec.partition("=")
    with Path(filename).open(encoding="utf-8") as source:
        data = (json.loads(line) for line in source) if kind == "stream" else json.load(source)
        yield from observations(kind, data)


def finite_json(value):
    if isinstance(value, dict):
        return {k: finite_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [finite_json(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", metavar="KIND=FILE")
    for result in replay(map(read_input, parser.parse_args().inputs)):
        print(json.dumps(finite_json(result), allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
