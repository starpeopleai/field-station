"""Place one unfinished native export beside its verified, closed source generation."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

from capacity_retention import save
from catalog_copy import mounted

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "uap-lab"))
from spool_session_storage import active_export, destination


def signature(p):
    st = p.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def verify(old, new):
    if old.is_symlink() or new.is_symlink() or not old.is_file() or not new.is_file():
        raise ValueError("Unexpected export entry")
    before = signature(old), signature(new)
    if before[0][2] > before[1][2]:
        raise ValueError("Partial file exceeds the surviving source")
    digest = hashlib.sha256()
    with old.open("rb") as a, new.open("rb") as b:
        while block := a.read(1024**2):
            if b.read(len(block)) != block:
                raise ValueError("Conflicting data in " + old.name)
            digest.update(block)
    if before != (signature(old), signature(new)):
        raise OSError("File changed during verification")
    return dict(old=before[0], new=before[1], sha256=digest.hexdigest())


def rehome(cfg, sid, gen):
    if not re.fullmatch(r"[0-9TZ]+-[a-f0-9]{6}", sid) or not re.fullmatch(r"run-[a-f0-9]+", gen):
        raise ValueError("Invalid recording or generation")
    root = Path(cfg["primary"])
    state = Path(cfg["state_dir"])
    generation = root / "capture-spool" / gen
    folder = root / "sessions" / sid
    hold = folder.parent / (".rehome-" + sid)
    journal = state / ("partial-session-" + sid + ".json")
    if not mounted(root, cfg["primary_uuid"]) or not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"]):
        raise OSError("Verified field volumes unavailable")
    if not (generation / "closed.json").is_file():
        raise ValueError("Source generation is still open")
    spec = destination(root, generation, folder)
    if not spec or spec["volume"] != cfg["buffer"]:
        raise ValueError("Missing registered source generation")
    target = Path(spec["target"])
    marker = target / ".field-export-source.json"
    provenance = dict(session=sid, generation=gen, identity=spec["identity"])
    event = json.loads((generation / "events" / (sid + ".json")).read_bytes())
    if event["session_id"] != sid or event["generation"] != gen or event["kind"] != "sustained_motion":
        raise ValueError("Event identity mismatch")
    with (
        active_export(generation / "events" / (sid + ".json")) as available,
        (state / ("placement-" + sid + ".lock")).open("a") as lock,
    ):
        if not available:
            raise BlockingIOError("Export is still active")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not folder.is_symlink():
            if {p.name for p in folder.iterdir()} != {"buffer-segments"} or (
                folder / "buffer-segments"
            ).is_symlink():
                raise ValueError("Expected one unpublished partial segment directory")
            if hold.exists() and not hold.is_symlink():
                raise ValueError("Unexpected previous generation")
            target.mkdir(parents=True, exist_ok=True)
            if marker.is_file():
                if json.loads(marker.read_bytes()) != provenance:
                    raise ValueError("Buffer target conflict")
            elif any(target.iterdir()):
                raise ValueError("Unknown buffer target")
            else:
                save(marker, provenance)
            segments = target / "buffer-segments"
            segments.mkdir(exist_ok=True)
            receipt = {}
            for old in (folder / "buffer-segments").iterdir():
                name = old.name
                if not re.fullmatch(r"(segment-[0-9]+\.mkv|frame-times-[0-9]+\.jsonl)", name):
                    raise ValueError("Unexpected partial segment filename")
                src = generation / name
                dst = segments / name
                if src.is_symlink() or not src.is_file():
                    raise OSError("Missing original " + name)
                if not dst.exists():
                    if name.endswith(".mkv"):
                        os.link(src, dst)
                    else:
                        shutil.copy2(src, dst)
                if name.endswith(".mkv") and not src.samefile(dst):
                    raise ValueError("Unverified segment target")
                if not name.endswith(".mkv"):
                    if src.stat().st_size != dst.stat().st_size:
                        raise ValueError("Timing journal length changed")
                    verify(src, dst)
                receipt[name] = verify(old, dst)
                if len(receipt) % 1024 == 0:
                    save(
                        state / ("placement-progress-" + sid + ".json"),
                        dict(epoch=time.time(), verified=len(receipt)),
                    )
            if set(receipt) != set(os.listdir(folder / "buffer-segments")):
                raise OSError("Source directory changed")
            for name, checked in receipt.items():
                old = folder / "buffer-segments" / name
                if signature(old) != checked["old"]:
                    checked_again = verify(old, segments / name)
                    if checked_again["sha256"] != checked["sha256"]:
                        raise OSError("Partial contents changed")
                    receipt[name] = checked_again
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.sync_volume_np(os.fsencode(target), 3) != 0:
                raise OSError(ctypes.get_errno(), "Buffer flush failed")
            result = dict(
                session=sid, generation=gen, target=str(target), verified=receipt, epoch=time.time()
            )
            save(journal, result)
            with (root / "capture-storage-pool.lock").open("a") as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                policy = root / "retention-policy.json"
                rules = json.loads(policy.read_bytes())
                key = str(folder.relative_to(root))
                aliases = rules.setdefault("storage_aliases", {})
                if key in aliases and aliases[key] != spec:
                    raise ValueError("Conflicting registration")
                if (folder / "manifest.json").exists():
                    raise OSError("Session publication raced placement")
                aliases[key] = spec
                save(policy, rules)
                if hold.is_symlink():
                    if os.readlink(hold) != str(target):
                        raise ValueError("Unexpected exchange target")
                else:
                    hold.symlink_to(target, target_is_directory=True)
                if libc.renamex_np(os.fsencode(folder), os.fsencode(hold), 2) != 0:
                    raise OSError(ctypes.get_errno(), "APFS directory exchange failed")
                if libc.sync_volume_np(os.fsencode(root), 3) != 0:
                    raise OSError(ctypes.get_errno(), "Primary flush failed")
        result = json.loads(journal.read_bytes())
        if (
            folder.resolve() != target
            or result["target"] != str(target)
            or json.loads(marker.read_bytes()) != provenance
        ):
            raise ValueError("Invalid exchange receipt")
        # Release only exact duplicates whose original and destination passed byte comparison.
        old_dir = hold / "buffer-segments"
        if old_dir.is_dir() and not hold.is_symlink() and not old_dir.is_symlink():
            for old in old_dir.iterdir():
                checked = result["verified"][old.name]
                new = target / "buffer-segments" / old.name
                if signature(old) != checked["old"] or signature(new) != checked["new"]:
                    if verify(old, new)["sha256"] != checked["sha256"]:
                        raise ValueError("Verified data changed")
                old.unlink()
            old_dir.rmdir()
            hold.rmdir()
        result["completed_epoch"] = time.time()
        save(journal, result)
        return dict(
            session=sid,
            verified_files=len(result["verified"]),
            verified_bytes=sum(v["old"][2] for v in result["verified"].values()),
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--generation", required=True)
    args = p.parse_args()
    print(json.dumps(rehome(json.loads(args.config.read_bytes()), args.session, args.generation)))
