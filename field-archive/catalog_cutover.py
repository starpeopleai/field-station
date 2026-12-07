"""Bind the live volume to its permanent service path with a recoverable maintenance transaction."""

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import uuid

from capacity_retention import save
from catalog_copy import disk, mounted
from catalog_failover import bootstrap, installed_fence, jobs, latest, launch, quiesce
from catalog_mount_guard import BINDING, MOUNT_METHOD, PHYSICAL_NAME, SYSTEM


def restore_jobs(plan):
    domain = "gui/" + str(os.getuid())
    for name, item in plan.items():
        if launch("enable", domain + "/" + name).returncode:
            raise OSError("Could not restore " + name)
        if item["loaded"]:
            bootstrap(domain, name, item["path"])


def original(cfg):
    root = Path(cfg["primary"])
    return (
        mounted(root, cfg["primary_uuid"])
        and (root / ".field-station-volume").read_text().strip() == cfg["marker"]
    )


def records(root):
    counts = {}
    for name, table in [("session-catalog", "sessions"), ("detection-arrivals", "arrivals")]:
        uri = (root / "station-runtime" / (name + ".sqlite")).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            counts[table] = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            samples = [
                db.execute(f"SELECT * FROM {table} ORDER BY rowid {order} LIMIT 1").fetchone()
                for order in ("ASC", "DESC")
            ]
            counts[table + "_sample"] = hashlib.sha256(repr(samples).encode()).hexdigest()
        if not counts[table]:
            raise ValueError("Empty " + table + " catalog")
    counts["manual_index"] = hashlib.sha256(
        (root / "uap-lab/live/manual-sessions.json").read_bytes()
    ).hexdigest()
    return counts


def pause_allowed():
    with urllib.request.urlopen("http://127.0.0.1:8090/api/session", timeout=8) as reply:
        state = json.load(reply)
    if "active" not in state or state["active"] is not None:
        raise ValueError("A recording is active or its state is unknown")
    for url in (
        "http://127.0.0.1:8092/api/training-control",
        "http://127.0.0.1:8090/api/model-training/status",
    ):
        with urllib.request.urlopen(url, timeout=8) as reply:
            training = json.load(reply)
        if training.get("busy") is not False or training.get("request_pending"):
            raise ValueError("Field model training is queued or running")


def restore(cfg, record):
    state = Path(cfg["state_dir"])
    root = Path(cfg["primary"])
    identity = cfg["primary_uuid"]
    if not original(cfg):
        info = disk(identity)
        if info.get("VolumeUUID") != identity:
            raise OSError("Original SSD unavailable during rollback")
        if root.is_mount():
            raise OSError("Conflicting volume at canonical path")
        if info.get("VolumeName") == PHYSICAL_NAME and info.get("MountPoint") == str(
            Path("/Volumes") / PHYSICAL_NAME
        ):
            # The primary is still at its own physical mount. Undo the verified rename.
            subprocess.run(["diskutil", "renameVolume", identity, root.name], check=True, timeout=30)
        (state / "maintenance").unlink(missing_ok=True)
        deadline = time.monotonic() + 75
        while not original(cfg) and time.monotonic() < deadline:
            time.sleep(1)
    if not original(cfg):
        raise OSError("Primary identity was not restored; writers remain fenced")
    (state / "freeze-request.json").unlink(missing_ok=True)
    (state / "maintenance").unlink(missing_ok=True)
    restore_jobs(record["jobs"])
    (state / "cutover-pending.json").unlink(missing_ok=True)


def recover_if_idle(cfg):
    state = Path(cfg["state_dir"])
    pending = state / "cutover-pending.json"
    with (state / "cutover.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "controlled_maintenance"
        if pending.exists():
            record = json.loads(pending.read_bytes())
            restore(cfg, record)
            save(
                state / "cutover-recovery.json", dict(epoch=time.time(), phase="restored_after_interruption")
            )
    return "maintenance_recovered"


def cutover(cfg):
    state = Path(cfg["state_dir"])
    pending = state / "cutover-pending.json"
    root = Path(cfg["primary"])
    stage = Path(cfg["standby"])
    identity = cfg["primary_uuid"]
    with (state / "cutover.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if pending.exists() or any((state / k).exists() for k in ("maintenance", "promoting", "promoted")):
            raise ValueError("An existing recovery transaction owns this mount")
        if (
            not original(cfg)
            or not mounted(stage, cfg["standby_uuid"])
            or not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"])
        ):
            raise ValueError("A required field volume is unavailable")
        if disk(identity).get("VolumeName") != root.name or (Path("/Volumes") / PHYSICAL_NAME).exists():
            raise ValueError("Unexpected volume name before cutover")
        binding = plistlib.loads(BINDING.read_bytes())
        if (
            BINDING.stat().st_uid != 0
            or (SYSTEM / "mount.lock").stat().st_uid != 0
            or binding
            != dict(
                primary_uuid=identity, primary=str(root), physical_name=PHYSICAL_NAME, state_dir=str(state),
                mount_method=MOUNT_METHOD,
            )
        ):
            raise ValueError("Installed root mount binding does not match")
        if launch("print", "system/app.starpeople.catalog-primary-mount").returncode:
            raise ValueError("Mount supervisor offline")
        observation = SYSTEM / "primary-observed.plist"
        receipt = plistlib.loads(observation.read_bytes())
        if (observation.stat().st_uid != 0 or receipt.get("uuid") != identity
                or receipt.get("primary") != str(root)
                or not receipt.get("device") or receipt["device"] != disk(identity).get("DeviceIdentifier")):
            raise ValueError("Supervisor has not verified this physical SSD at its service path")
        drill = json.loads((state / "drill.json").read_bytes())
        if (drill["result"], drill["primary_uuid"], drill["standby_uuid"]) != (
            "passed",
            identity,
            cfg["standby_uuid"],
        ):
            raise ValueError("Verified recovery drill required")
        if "encrypted mounted file survives rebind" not in drill.get("checks", []):
            raise ValueError("Verified encrypted-volume mount move required")
        checkpoint = latest(cfg, time.time())
        if checkpoint.get("source_uuid") != identity or checkpoint.get("projection_version") != 2:
            raise ValueError("Latest field worker has not verified the primary yet")
        plan = jobs(cfg)
        replica = "app.ufo-files.field.catalog-replica"
        if not plan.get(replica, {}).get("loaded"):
            raise ValueError("Replica service is not running")
        for service, name in (
            ("local-https", "station-runtime/local-https/caddy"),
            ("public-web", "station-runtime/public-access/readonly.py"),
            ("youtube", "station-runtime/youtube/encoder.json"),
        ):
            if plan.get("app.ufo-files.field." + service, {}).get("loaded"):
                if not (stage / name).is_file() or (
                    service == "local-https" and not os.access(stage / name, os.X_OK)
                ):
                    raise ValueError("Missing standby service dependency: " + name)
        pause_allowed()
        record = dict(epoch=time.time(), jobs=plan)
        token = uuid.uuid4().hex
        # The worker keeps following through the maintenance fence until its final barrier.
        with (SYSTEM / "mount.lock").open("rb") as mount_lock:
            fcntl.flock(mount_lock, fcntl.LOCK_EX)
            if not original(cfg) or (state / "promoting").exists() or (state / "promoted").exists():
                raise ValueError("Catalog authority changed during preflight")
            save(pending, record)
            save(state / "freeze-request.json", dict(token="pre-" + token))
            save(state / "maintenance", dict(epoch=time.time()))
        try:
            pause_allowed()
            quiesce({n: i for n, i in plan.items() if n != replica})
            save(state / "freeze-request.json", dict(token=token))
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                ack = state / "freeze-complete.json"
                if ack.exists() and json.loads(ack.read_bytes()).get("token") == token:
                    break
                time.sleep(1)
            else:
                raise TimeoutError("No quiesced catalog checkpoint")
            quiesce({replica: plan[replica]})
            proof = latest(cfg, time.time())
            subprocess.run([str(state / "catalog-events"), "--sync", str(stage)], check=True, timeout=60)
            frozen = records(root)
            if frozen != records(stage):
                raise ValueError("Quiesced standby differs from primary catalog")
            record.update(records=frozen, checkpoint=proof)
            save(pending, record)
            subprocess.run(["diskutil", "renameVolume", identity, PHYSICAL_NAME], check=True, timeout=30)
            info = disk(identity)
            if info.get("VolumeUUID") != identity or info.get("VolumeName") != PHYSICAL_NAME:
                raise ValueError("Unexpected disk after rename")
            bind_started = time.time()
            (state / "maintenance").unlink()
            # The supervisor moves the mounted SSD in place, preserving its APFS encryption key.
            deadline = time.monotonic() + 80
            while not original(cfg) and time.monotonic() < deadline:
                error_path = SYSTEM / "mount-error.plist"
                if error_path.exists():
                    failure = plistlib.loads(error_path.read_bytes())
                    if failure.get("uuid") == identity and failure.get("epoch", 0) >= bind_started:
                        raise OSError("Mount supervisor: " + failure["error"])
                time.sleep(1)
            if not original(cfg) or disk(root).get("VolumeName") != PHYSICAL_NAME:
                raise OSError("UUID rebind failed")
            if records(root) != frozen:
                raise OSError("Catalog changed across rebind")
            with tempfile.NamedTemporaryFile(dir=root, prefix=".catalog-binding-") as probe:
                probe.write(token.encode())
                probe.flush()
                os.fsync(probe.fileno())
                probe.seek(0)
                if probe.read() != token.encode():
                    raise OSError("Primary write probe failed")
            witness = dict(
                epoch=time.time(),
                primary_uuid=identity,
                physical_name=PHYSICAL_NAME,
                records=frozen,
                checkpoint=proof,
            )
            save(state / "binding-verified.json", witness)
            if not installed_fence(cfg):
                raise ValueError("Installed UUID fence failed validation")
            restore(cfg, record)
            save(state / "cutover-result.json", dict(witness, services_resumed=time.time()))
            return witness
        except BaseException:
            restore(cfg, record)
            raise


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    print(json.dumps(cutover(json.loads(p.parse_args().config.read_bytes()))))
