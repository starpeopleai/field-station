"""Keep a manual request's immutable review snapshot across HQ disconnects."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def job_dir(out, request):
    if not re.fullmatch("[a-f0-9]{32}", request):
        raise ValueError("Invalid manual training request")
    return out.parent / "snapshot-requests" / request


def result(job, lab, out, request):
    path = job / "result.json"
    if not path.exists():
        return None
    record = json.loads(path.read_bytes())
    if (record["request"], record["lab"], record["out"]) != (request, str(lab), str(out)):
        raise ValueError("Snapshot request belongs to different inputs")
    if record["phase"] == "complete":
        fp = record["fingerprint"]
        if not re.fullmatch("[a-f0-9]{64}", fp) or not (out / fp / "reviews.json").is_file():
            raise ValueError("Completed review snapshot is unavailable")
    return record


def record_result(job, lab, out, request, **fields):
    save(job / "result.json", dict(request=request, lab=str(lab), out=str(out), **fields))


def check(lab, out, request):
    job = job_dir(out, request)
    job.mkdir(parents=True, exist_ok=True)
    with (job / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"phase": "preparing"}
        completed = result(job, lab, out, request)
        if completed:
            return completed
        # The child inherits this same locked open file description. A lost RPC
        # can poll again without creating a second worker or losing its result.
        with (job / "worker.log").open("a") as log:
            subprocess.Popen(
                [sys.executable, __file__, "--lab", str(lab), "--out", str(out),
                 "--request", request, "--worker-fd", str(lock.fileno())],
                pass_fds=(lock.fileno(),), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )
        return {"phase": "preparing"}


def work(lab, out, request, fd):
    from snapshot import export
    job = job_dir(out, request)
    with os.fdopen(fd, "a") as lock:
        if not os.path.samestat(os.fstat(lock.fileno()), (job / "worker.lock").stat()):
            raise ValueError("Snapshot lock identity changed")
        try:
            snapshot = export(lab, out)
        except Exception as exc:
            record_result(job, lab, out, request, phase="failed", error=str(exc))
            raise
        record_result(job, lab, out, request, phase="complete", **snapshot)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--worker-fd", type=int)
    args = parser.parse_args()
    lab, out = args.lab.resolve(strict=True), args.out.resolve()
    if args.worker_fd is None:
        print(json.dumps(check(lab, out, args.request)))
    else:
        work(lab, out, args.request, args.worker_fd)
