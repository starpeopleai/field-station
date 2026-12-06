"""Maintain a writable field catalog on an independently mounted APFS standby."""

import contextlib
import ctypes
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time


# These trees contain catalog records mixed with source media. Only approved
# metadata formats are replicated. Registered external capture generations are links.
TOP = {
    "sessions",
    "notifications",
    "retention",
    "uap-lab",
    "review-training-staging",
    "station-runtime",
    "capture-spool",
    "signal-spool",
    "recognition-runtime",
    "station-location",
    "archive-tags",
    "manual-deletions",
    "model-selections",
    "training-data",
    "public-dashboard",
    "manual-archive-uploads",
    "auto-training",
}
CHILDREN = {
    "notifications": {"outbox"},
    "auto-training": set(),
    "station-runtime": {"capture", "youtube", "local-https", "field-station", "public-access"},
    "uap-lab": {
        "live",
        "videos",
        "models",
        "email-reviews",
        "recognition",
        "provisional-queue",
        "publication",
        "retirement-history",
        "provisional-training",
        "archive-decisions",
        "omission-queue",
        "queue-clear-history",
        "observation-metrics",
        "model-inspector",
        "negative-backlog-history",
        "runs",
    },
    "recognition-runtime": {"partitions"},
    "signal-spool": {"wide", "narrow"},
}
ROOT_FILES = {
    ".field-station-volume",
    "session-catalog-invalid",
    "capture-storage-pool.json",
    "retention-policy.json",
    "station-settings.json",
}
SQLITES = {
    "station-runtime/session-catalog.sqlite",
    "station-runtime/detection-arrivals.sqlite",
    "uap-lab/sustained-sessions.sqlite3",
    "uap-lab/negative-backlog-features.sqlite",
    "recognition-runtime/results.sqlite",
    "uap-lab/model-inspector/object-scores.sqlite",
    "uap-lab/observation-metrics/events.sqlite3",
    "uap-lab/observation-metrics/capture-times-v3.sqlite3",
    "uap-lab/observation-metrics/capture-times-v2.sqlite3",
}
EXCLUDED = {
    "__pycache__",
    ".DS_Store",
    "buffer-segments",
    "frames",
    "thumbnails",
    "renders",
    "logs",
    "sources",
}
METADATA = {".json", ".csv", ".txt", ".yaml", ".yml", ".plist"}
SPOOL_RECORDS = {
    "active.json",
    "generation.json",
    "closed.json",
    "analysis-ack.json",
    "recognition-ack.json",
    "recognition-required.json",
}


def disk(path):
    result = subprocess.run(
        ["/usr/sbin/diskutil", "info", "-plist", str(path)], capture_output=True, timeout=10
    )
    if result.returncode:
        return {}
    return plistlib.loads(result.stdout)


def mounted(path, identity):
    path = Path(path)
    return path.is_mount() and disk(path).get("VolumeUUID") == identity


def allowed(rel, directory=False):
    parts = rel.parts
    if not parts:
        return True
    if any(p == ".." or p in EXCLUDED or p.startswith(".") for p in parts):
        return rel.as_posix() == ".field-station-volume"
    if len(parts) == 1:
        return parts[0] in TOP if directory else parts[0] in ROOT_FILES
    if parts[0] not in TOP:
        return False
    if len(parts) > 2 and parts[0] in CHILDREN and parts[1] not in CHILDREN[parts[0]]:
        return False
    if directory:
        if parts[:2] == ("station-runtime", "public-access") or parts[0] == "public-dashboard":
            return len(parts) <= 2
        if parts[0] in CHILDREN and len(parts) == 2:
            return parts[1] in CHILDREN[parts[0]]
        if parts[:2] == ("recognition-runtime", "partitions"):
            return len(parts) == 2
        if parts[0] == "notifications":
            return len(parts) <= 3
        if parts[0] in {"sessions", "capture-spool", "signal-spool"}:
            return len(parts) <= 2
        if parts[:2] == ("uap-lab", "videos"):
            return len(parts) <= 3
        return True
    name = parts[-1]
    if any(x in name for x in (".before-", ".backup-", ".tmp-")) or name.endswith((".tmp", ".lock", ".log")):
        return False
    if rel.as_posix() in SQLITES:
        return True
    if len(parts) == 2 and parts[0] == "retention" and rel.suffix == ".jsonl":
        return True
    if parts[0] == "auto-training":
        return name in {"web-training.json", "metrics.json"}
    if parts[0] == "capture-spool":
        return name in SPOOL_RECORDS
    if parts[0] == "signal-spool":
        return name == "live.json"
    if parts[:2] == ("station-runtime", "local-https"):
        return name in {"caddy", "Caddyfile", "deployment.json", "instance.uuid"} or rel.suffix in {
            ".crt",
            ".cer",
            ".key",
            ".json",
        }
    if parts[:2] == ("station-runtime", "public-access"):
        return len(parts) == 3 and name in {"readonly.py", "public-readonly.css", "public-readonly.js"}
    if parts[0] == "public-dashboard":
        return len(parts) == 2 and (rel.suffix == ".json" or name == "camera.jpg")
    if parts[:2] == ("station-runtime", "youtube"):
        return name in {
            "encoder.json",
            "session-config.json",
            "sessions.json",
            "sessions.last-good.json",
            "thumbnail-config.json",
            "standby.jpg",
            "annotation-standby.jpg",
        }
    if parts[:2] == ("uap-lab", "models"):
        return True
    return rel.suffix.lower() in METADATA


def atomic_file(target, writer, sync=True):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".replicate-", delete=False) as out:
        pending = Path(out.name)
    try:
        writer(pending)
        if sync:
            with pending.open("rb") as f:
                os.fsync(f.fileno())
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


class Copy:
    def __init__(self, cfg):
        self.cfg = cfg
        self.source = Path(cfg["primary"])
        self.target = Path(cfg["standby"])
        if not mounted(self.source, cfg["primary_uuid"]) or not mounted(self.target, cfg["standby_uuid"]):
            raise OSError("Catalog volume identity unavailable")
        if (self.target / ".catalog-standby-id").read_text() != cfg["standby_uuid"]:
            raise OSError("Wrong standby")
        if (self.source / ".field-station-volume").read_text().strip() != cfg["marker"]:
            raise OSError("Wrong source marker")
        self.srcdev = self.source.stat().st_dev
        self.dstdev = self.target.stat().st_dev
        self.buffer = Path(cfg["buffer"])
        self.buffer_online = mounted(self.buffer, cfg["buffer_uuid"])
        self.aliases = json.loads((self.source / "retention-policy.json").read_bytes()).get(
            "storage_aliases", {}
        )
        self.copied = 0
        self.next_check = 0
        self.seeding = False
        self.pruning = False

    def check(self):
        if self.source.stat().st_dev != self.srcdev or self.target.stat().st_dev != self.dstdev:
            raise OSError("Catalog mount changed during replication")
        if (
            shutil.disk_usage(self.target).free < 2 * 1024**3
            or shutil.disk_usage(self.target.parent).free < 16 * 1024**3
        ):
            raise OSError("Catalog standby reserve reached")

    def safe_parent(self, rel):
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            raise ValueError("Invalid relative catalog path")
        if (self.target / rel).parent.resolve() != self.target / rel.parent:
            raise ValueError("Standby parent is a link")
        if any(
            p.is_symlink() for p in (self.source.joinpath(*rel.parts[:i]) for i in range(1, len(rel.parts)))
        ):
            raise ValueError("Source parent is a link")

    def link(self, rel):
        src = self.source / rel
        dst = self.target / rel
        raw = Path(os.readlink(src))
        logical = Path(os.path.normpath(raw if raw.is_absolute() else src.parent / raw))
        if logical.is_relative_to(self.source):
            target = os.path.relpath(self.target / logical.relative_to(self.source), dst.parent)
        else:
            spec = self.aliases.get(rel.as_posix(), {})
            if not (
                self.buffer_online
                and spec.get("volume") == str(self.buffer)
                and spec.get("target") == str(logical)
                and logical.is_relative_to(self.buffer)
                and (self.buffer / ".field-spool-volume").read_text().strip() == spec.get("identity")
            ):
                if dst.is_symlink():
                    dst.unlink()
                return
            target = str(logical)
        if dst.is_symlink() and os.readlink(dst) == target:
            return
        if dst.exists() and not dst.is_symlink():
            # A partial session may have had only excluded video segments before
            # the exporter registered its verified buffer location.
            if dst.is_dir() and not any(dst.iterdir()):
                dst.rmdir()
            else:
                raise OSError("Catalog link conflicts with existing data")
        tmp = dst.with_name(".link-" + dst.name)
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target)
        tmp.replace(dst)

    def regular(self, rel, st):
        src = self.source / rel
        dst = self.target / rel
        transform = rel.as_posix() in {"retention-policy.json", "capture-storage-pool.json"}
        if dst.is_symlink():
            raise OSError("Catalog file conflicts with an alias")
        if dst.is_file():
            found = dst.stat()
            if found.st_mtime_ns == st.st_mtime_ns and (transform or found.st_size == st.st_size):
                return

        def copy(pending, source=src):
            with source.open("rb") as inp, pending.open("wb") as out:
                before = os.fstat(inp.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_dev != self.srcdev:
                    raise OSError("Source changed device")
                if transform:
                    value = json.load(inp)
                    if rel.name == "retention-policy.json":
                        self.aliases = value.get("storage_aliases", {})
                        value["volume_uuid"] = self.cfg["standby_uuid"]
                    else:
                        value["allow_primary_capture"] = False
                    out.write(json.dumps(value).encode())
                else:
                    shutil.copyfileobj(inp, out, 1024**2)
                after = os.fstat(inp.fileno())
                if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                ):
                    raise BlockingIOError(f"Catalog source changed during copy: {rel}")
            if rel.as_posix() == "station-runtime/local-https/caddy":
                pending.chmod(0o700)
            os.utime(pending, ns=(before.st_mtime_ns, before.st_mtime_ns))

        try:
            atomic_file(dst, copy, sync=not self.seeding)
        except BlockingIOError:
            # An append can race a large receipt journal. Clone its current bytes on
            # the verified source APFS volume, then publish that immutable revision.
            self.check()
            with tempfile.TemporaryDirectory(prefix=".catalog-clone-", dir=self.source) as temporary:
                clone = Path(temporary) / "revision"
                with src.open("rb") as live:
                    if os.fstat(live.fileno()).st_dev != self.srcdev:
                        raise OSError("Catalog source moved during clone")
                    directory = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        libc = ctypes.CDLL(None, use_errno=True)
                        if libc.fclonefileat(live.fileno(), directory, b"revision", 0) != 0:
                            raise OSError(ctypes.get_errno(), f"Could not snapshot changing file {rel}")
                    finally:
                        os.close(directory)
                atomic_file(dst, lambda pending: copy(pending, clone), sync=not self.seeding)
        self.copied += 1

    def database(self, rel):
        src = self.source / rel
        dst = self.target / rel
        if dst.is_symlink():
            raise OSError("Unexpected SQLite link")

        def backup(pending):
            deadline = time.monotonic() + 180

            def progress(*_):
                if time.monotonic() > deadline:
                    raise TimeoutError("SQLite snapshot exceeded its budget")

            with (
                contextlib.closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=3)) as live,
                contextlib.closing(sqlite3.connect(pending)) as replica,
            ):
                live.execute("BEGIN")
                live.execute("SELECT count(*) FROM sqlite_master").fetchone()
                live.backup(replica, pages=1024, progress=progress, sleep=0.02)
                replica.execute("PRAGMA journal_mode=DELETE")
                if replica.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("Catalog database integrity check failed")

        atomic_file(dst, backup)
        self.copied += 1

    def visit(self, rel, *, recursive=True):
        src = self.source / rel
        dst = self.target / rel
        if not (allowed(rel, True) or allowed(rel)):
            return
        try:
            st = src.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode):
            if allowed(rel, True) or allowed(rel):
                self.link(rel)
        elif stat.S_ISDIR(st.st_mode) and allowed(rel, True):
            if dst.is_symlink():
                raise OSError("Unsafe standby directory")
            dst.mkdir(exist_ok=True)
            spool = rel.parts[0] == "capture-spool" and len(rel.parts) == 2
            if self.pruning:
                current = {k for k in SPOOL_RECORDS if (src / k).exists()} if spool else set(os.listdir(src))
                for entry in dst.iterdir():
                    if entry.name.startswith(".") or entry.name in current:
                        continue
                    self.check()
                    if entry.is_symlink() or entry.is_file():
                        entry.unlink()
                    elif entry.is_dir():
                        shutil.rmtree(entry)
            if recursive and spool:
                for name in SPOOL_RECORDS:
                    self.visit(rel / name)
            elif recursive:
                with os.scandir(src) as entries:
                    for item in entries:
                        if time.monotonic() >= self.next_check:
                            self.check()
                            self.next_check = time.monotonic() + 2
                        child = rel / item.name
                        try:
                            self.visit(child)
                        except FileNotFoundError:
                            self.check()
                            if os.path.lexists(self.source / child):
                                raise
        elif stat.S_ISREG(st.st_mode) and allowed(rel):
            if rel.as_posix() in SQLITES:
                self.database(rel)
            else:
                self.regular(rel, st)
