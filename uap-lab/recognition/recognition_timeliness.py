"""Offline recognition timing. Emit one JSON line per observation, in input order.

Usage: python recognition_timeliness.py stream=samples.jsonl telemetry=polls.json
Other inputs are check= (rows), deployment= (samples), snapshot= (live).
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
    if kind == "deployment":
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


def measure(row):
    s, h = row.status, row.capture
    g, cg = s.get("generation"), h.get("generation")
    seq, frames = s.get("last_sequence"), h.get("captured_frames")
    durable, pts = s.get("durable_sequence"), h.get("last_pts_seconds")
    latency, analyzed = s.get("latency_seconds"), s.get("last_pts_seconds")
    ack = mapping(row.raw.get("ack"))
    same = identifier(g) and g == cg
    end = frames - 1 if same and count(frames) and frames else None
    ack_ok = (row.raw.get("ack") in (None, {}) or
              (identifier(g) and ack.get("generation") == g and ack.get("integrity_ok") is True
               and count(ack.get("last_sequence"))))
    durable_ok = (identifier(g) and ack_ok and count(durable)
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
        ack=ack, ack_valid=ack_ok if ack or not ack_ok else None,
        pts_lag=pts - analyzed if same and number(pts) and number(analyzed) else None,
        frame_latency=latency if number(latency) and latency >= 0 else None,
        reported_backlog=s.get("backlog_frames"),
        capture_counters={k: h.get(k) for k in ("device_dropped_frames", "overwritten_frames",
                                               "timestamp_gap_count", "inferred_missing_frames")},
        reported_missing=s.get("missing_frames"), integrity_ok=s.get("integrity_ok"),
        runtime=dict(row.recorded, ready=s.get("runtime_ready"), error=s.get("error")),
    )


def invalid(row, m):
    s = row.status
    if not all(identifier(m[k]) for k in ("generation", "model")) or not count(m["last_sequence"]):
        return "incomplete"
    if m["mode"] in ("standby", "restart", "schedule_disabled"):
        return m["mode"]
    if (row.raw.get("error") or s.get("error") or s.get("phase") != "shadow_analysis"
            or ("runtime_ready" in s and s["runtime_ready"] is not True)
            or ("integrity_ok" in s and s["integrity_ok"] is not True)):
        return "unavailable"
    # The telemetry projection omits readiness. Its lag is still measurable.
    if row.kind != "telemetry" and "runtime_ready" not in s:
        return "incomplete"
    if (("backlog_frames" in s and not count(m["reported_backlog"]))
            or ("latency_seconds" in s and m["frame_latency"] is None)):
        return "incomplete"
    if "frame_epoch" in s and (not number(m["frame_epoch"]) or not number(m["updated_epoch"])
                               or m["frame_epoch"] > m["updated_epoch"]):
        return "invalid_frame_time"
    if row.kind == "stream" and not (count(m["slot"]) and number(m["mono"])):
        return "incomplete"
    if row.paired:
        if m["generation"] != m["capture_generation"] or m["ack_valid"] is False:
            return "generation_or_ack"
        if (m["mode"] != "active" or m["integrity_ok"] is not True
                or not number(m["pts_lag"]) or m["analysis_gap"] is None):
            return "incomplete"
        if min(m["pts_lag"], m["analysis_gap"]) < 0:
            return "inconsistent"
        if s.get("durable_sequence") is not None and (
                m["durable_sequence"] is None or m["durable_sequence"] > m["last_sequence"]):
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
    for old, new, keys in (
        (a.capture, b.capture, ("captured_frames", "last_frame_epoch", "last_pts_seconds",
                               "device_dropped_frames", "overwritten_frames")),
        (a.status, b.status, ("updated_epoch", "last_sequence", "last_pts_seconds", "durable_sequence",
                             "frame_epoch", "run_frames", "analyzed_frames")),
    ):
        for key in keys:
            if number(old.get(key)) and number(new.get(key)) and new[key] < old[key]:
                return "reversed_" + key
    if b.paired:
        if (b.capture["captured_frames"] > a.capture["captured_frames"]
                and b.capture["last_pts_seconds"] == a.capture["last_pts_seconds"]):
            return "stagnant_capture_pts"
        if (b.status["last_sequence"] > a.status["last_sequence"]
                and b.status["last_pts_seconds"] == a.status["last_pts_seconds"]):
            return "stagnant_analysis_pts"
    if b.status["updated_epoch"] == a.status["updated_epoch"]:
        return "repeat" if b.status == a.status else "conflicting_update"
    if b.status["updated_epoch"] - a.status["updated_epoch"] >= MAX_UPDATE_GAP:
        return "update_gap"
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


def warning_step(previous, row, m, anchor):
    """Return the sample classification, next comparable row and warning anchor."""
    reason = invalid(row, m)
    if reason:
        return reason, None, None
    step = transition(previous, row) if previous else "initial"
    if m["freshness"] == "stale":
        if not (step == "repeat" and row.paired and m["capture_age"] <= 3
                and m["status_age"] < MAX_UPDATE_GAP):
            return "stale", None, None
    if step.startswith(("reversed_", "stagnant_")) or step == "conflicting_update":
        return step, None, None
    if step == "repeat":
        return step, row, anchor
    lag = m["pts_lag"] if row.paired else m["frame_latency"]
    if step != "advance" or lag <= 60:
        return step, row, None
    return step, row, m["updated_epoch"] if anchor is None else anchor


def replay(intervals):
    """Pure ordered replay. Keep last evidence of outstanding work across files.

    A first sample establishes position. Only advancing updates can start or
    confirm a warning. An unchanged status can age out between updates while
    capture is still sampled continuously. Such polls cannot vote or refresh
    the anchor. A stale *new* status or stale capture breaks the interval.
    """
    pending = {}
    for index, rows in enumerate(intervals):
        previous = prior = anchor = None
        for offset, row in enumerate(rows):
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
            step, previous, anchor = warning_step(previous, row, m, anchor)
            m["step"] = step
            m["lag_basis"] = "native_pts" if row.paired else "received_frame_latency"
            m["anchor_epoch"] = anchor
            m["warning"] = step == "advance" and anchor is not None and m["updated_epoch"] - anchor >= 5
            outstanding = any(count(n) and n > 0 for n in (
                m["analysis_gap"], m["durable_gap"], m["reported_backlog"]))
            # Fresh capture can add work while the recognition update repeats.
            # An aged repeat can bridge votes but cannot refresh this evidence.
            if previous is not None and m["freshness"] in ("fresh", "logged") and outstanding:
                if g not in pending or m["updated_epoch"] >= pending[g]["updated_epoch"]:
                    pending[g] = {k: m[k] for k in (
                        "generation", "model", "updated_epoch", "last_sequence", "reported_backlog",
                        "analysis_gap", "durable_gap", "pts_lag", "frame_latency", "status_age")}
            # No terminal receipts in these projections. Never extrapolate an
            # oldest pending frame, infer clearance or age it on a new clock.
            m["unresolved"] = [dict(v) for k, v in pending.items()
                               if k != g or m["mode"] == "draining"]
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
