"""Keep exported video segments on the verified disk that already owns the originals."""

from contextlib import contextmanager
import fcntl
import errno
import filecmp
import shutil
import json
import os
from pathlib import Path
import re
import tempfile


@contextmanager
def active_export(path):
    # The same lock protects export placement and recovery of a partially copied session.
    with path.with_name(path.name + ".export.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        pending.unlink(missing_ok=True)


def destination(station, generation, folder):
    if generation.stat().st_dev == folder.parent.stat().st_dev:
        return None
    policy = station / "retention-policy.json"
    if not policy.is_file():
        return None
    if folder.parent != station / "sessions" or not re.fullmatch(r"[0-9TZ]+-[a-f0-9]{6}", folder.name):
        raise ValueError("Invalid session identifier")
    aliases = json.loads(policy.read_bytes()).get("storage_aliases", {})
    entry = aliases.get(str(generation.relative_to(station)))
    if not entry:
        return None
    volume = Path(entry["volume"])
    if (
        not volume.is_mount()
        or generation.resolve() != Path(entry["target"])
        or not generation.resolve().is_relative_to(volume)
        or (volume / ".field-spool-volume").read_text().strip() != entry["identity"]
    ):
        raise OSError("Capture generation volume identity changed")
    target = volume / "field-hot" / "sessions" / folder.name
    if target.resolve() != target:
        raise ValueError("Unexpected alias in export destination")
    return dict(volume=str(volume), target=str(target), identity=entry["identity"])


def retain_segment(source, target):
    if target.is_symlink() or source.is_symlink():
        raise ValueError("Unexpected video segment alias")
    if target.exists():
        if target.samefile(source) or filecmp.cmp(source, target, shallow=False):
            return
    else:
        try:
            os.link(source, target)
            return
        except OSError as exc:
            if exc.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP):
                raise
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".export-", delete=False) as stream:
        pending = Path(stream.name)
    try:
        shutil.copy2(source, pending)
        if not filecmp.cmp(source, pending, shallow=False):
            raise OSError("Segment copy verification failed")
        with pending.open("rb") as data:
            os.fsync(data.fileno())
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def prepare(station, generation, folder):
    if os.path.lexists(folder) and not folder.is_symlink():
        return
    spec = destination(station, generation, folder)
    if not spec:
        if folder.is_symlink():
            raise ValueError("Unregistered export destination")
        return
    with (station / "capture-storage-pool.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        policy = station / "retention-policy.json"
        settings = json.loads(policy.read_bytes())
        aliases = settings.setdefault("storage_aliases", {})
        key = str(folder.relative_to(station))
        target = Path(spec["target"])
        if folder.is_symlink():
            if aliases.get(key) != spec or folder.resolve() != target:
                raise ValueError("Conflicting session storage alias")
            return
        if folder.exists():
            return
        if key in aliases and aliases[key] != spec:
            raise ValueError("Existing session storage registration differs")
        provenance = dict(session=folder.name, generation=generation.name, identity=spec["identity"])
        marker = target / ".field-export-source.json"
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        if marker.is_file():
            if json.loads(marker.read_bytes()) != provenance:
                raise ValueError("Session export destination belongs to another generation")
        elif any(target.iterdir()):
            raise ValueError("Unidentified data in the export destination")
        else:
            save(marker, provenance)
        aliases[key] = spec
        save(policy, settings)
        folder.symlink_to(target, target_is_directory=True)
