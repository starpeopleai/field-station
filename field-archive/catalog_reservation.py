"""Verify macOS same-name mount arbitration on disposable images, then arm the catalog."""

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time

from capacity_retention import save
from catalog_copy import disk, mounted
from catalog_cutover import original, records
from catalog_failover import attach as attach_catalog
from catalog_failover import latest, installed_fence, jobs, launch
from catalog_mount_guard import BINDING, SYSTEM, RESERVE_METHOD, reserve_path, reserved


def exercise_slot(slot, identity, state):
    if not reserved(slot, identity) or slot.stat().st_uid != os.getuid():
        raise ValueError("Verified system reservation required")
    inode = slot.stat().st_ino
    with tempfile.TemporaryDirectory(dir=state) as temp, ExitStack() as cleanup:
        def image(name):
            path = Path(temp) / (name + ".dmg")
            subprocess.run(["hdiutil", "create", "-quiet", "-size", "32m", "-fs", "APFS",
                            "-volname", slot.name, str(path)], check=True, timeout=60)
            return path

        def attach(path, explicit):
            args = ["hdiutil", "attach", "-plist", "-nobrowse"]
            if explicit:
                args.extend(["-mountpoint", str(slot)])
            result = subprocess.check_output([*args, str(path)], timeout=60)
            entry, = [row for row in plistlib.loads(result)["system-entities"] if row.get("mount-point")]
            point = Path(entry["mount-point"])
            uid = disk(entry["dev-entry"])["VolumeUUID"]
            detached = False
            def detach():
                nonlocal detached
                if detached:
                    return
                if mounted(point, uid):
                    subprocess.run(["hdiutil", "detach", str(point)], capture_output=True,
                                   check=True, timeout=60)
                detached = True
            cleanup.callback(detach)
            if not mounted(point, uid) or (point == slot) != explicit:
                raise OSError("macOS did not respect the permanent reservation")
            return point, detach

        old_image, new_image = image("returning"), image("standby")
        new, detach_new = attach(new_image, True)
        new_uuid = disk(new)["VolumeUUID"]
        (new / ".catalog-standby-id").write_text(new_uuid)
        (new / "committed").write_text("standby")
        detach_new()
        if not reserved(slot, identity) or slot.stat().st_ino != inode:
            raise OSError("Reservation disappeared on unmount")
        old, detach_old = attach(old_image, False)
        (old / "primary-only").write_text("old")
        def detach_catalog():
            if mounted(slot, new_uuid):
                subprocess.run(["hdiutil", "detach", str(slot)], capture_output=True, check=True, timeout=60)
        cleanup.callback(detach_catalog)
        attach_catalog(dict(primary=str(slot), primary_uuid=identity, standby_uuid=new_uuid,
                            image=str(new_image), mount_strategy=RESERVE_METHOD), False)
        new = slot
        if (new / "committed").read_text() != "standby" or (new / "primary-only").exists():
            raise OSError("Stale disk captured the service path")
        detach_old()
        old, _ = attach(old_image, False)
        if (old / "committed").exists() or (old / "primary-only").read_text() != "old":
            raise OSError("Returning disk contents changed")
    if not reserved(slot, identity) or slot.stat().st_ino != inode:
        raise OSError("Reservation missing after test cleanup")


def arm(config):
    cfg = json.loads(config.read_bytes())
    state = Path(cfg["state_dir"])
    uid = cfg["primary_uuid"]
    with (state / "cutover.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any((state / n).exists() for n in ("maintenance","cutover-pending.json","promoting","promoted","reserve-request")):
            raise ValueError("Existing maintenance or promotion")
        binding = plistlib.loads(BINDING.read_bytes())
        observation = SYSTEM / "primary-observed.plist"
        receipt = plistlib.loads(observation.read_bytes())
        if (BINDING.stat().st_uid != 0 or observation.stat().st_uid != 0
                or binding.get("mount_method") != RESERVE_METHOD or receipt.get("method") != RESERVE_METHOD
                or binding.get("primary_uuid") != uid or receipt.get("uuid") != uid
                or receipt.get("primary") != cfg["primary"] or binding.get("state_dir") != str(state)
                or receipt.get("device") != disk(uid).get("DeviceIdentifier")):
            raise ValueError("System supervisor has not verified the live physical drive")
        if not original(cfg) or not mounted(Path(cfg["standby"]), cfg["standby_uuid"]) or not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"]):
            raise OSError("Required field volume unavailable")
        stage = Path(cfg["standby"])
        if (stage / ".catalog-standby-id").read_text() != cfg["standby_uuid"]:
            raise OSError("Standby marker mismatch")
        plan = jobs(cfg)
        if not plan.get("app.ufo-files.field.catalog-replica", {}).get("loaded"):
            raise OSError("Catalog replication is offline")
        for name in cfg["resume_jobs"]:
            if not plan.get(name, {}).get("loaded"):
                continue
            job = plistlib.loads(Path(plan[name]["path"]).read_bytes())
            if job["Label"] != name or "Program" in job or not job.get("ProgramArguments"):
                raise ValueError("Unable to guard launch agent " + name)
            for key in ("WorkingDirectory", "StandardOutPath", "StandardErrorPath"):
                if key in job and Path(job[key]).resolve().is_relative_to("/Volumes"):
                    raise ValueError("Launch agent opens external storage before its identity check: " + name)
        for suffix, rel in (("local-https", "station-runtime/local-https/caddy"),
                            ("public-web", "station-runtime/public-access/readonly.py"),
                            ("youtube", "station-runtime/youtube/encoder.json")):
            if plan.get("app.ufo-files.field." + suffix, {}).get("loaded") and not (stage / rel).is_file():
                raise OSError("Missing standby service file: " + rel)
        drill = json.loads((state / "drill.json").read_bytes())
        if (drill.get("result") != "passed" or drill.get("primary_uuid") != uid
                or drill.get("standby_uuid") != cfg["standby_uuid"] or "standby launch gate" not in drill.get("checks", [])):
            raise ValueError("Run the matching catalog recovery drill")
        with (SYSTEM / "mount.lock").open("rb") as arbitration:
            fcntl.flock(arbitration, fcntl.LOCK_EX)
            exercise_slot(reserve_path(uid), uid, state)
        proof = latest(cfg, time.time())
        if proof.get("source_uuid") != uid or proof.get("projection_version") != 2:
            raise ValueError("Standby has not verified the live catalog")
        counts = records(Path(cfg["primary"]))
        if counts != records(Path(cfg["standby"])):
            raise ValueError("Primary and standby catalogs differ at this checkpoint")
        if not original(cfg) or not mounted(stage, cfg["standby_uuid"]) or not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"]):
            raise OSError("Field volume identity changed during verification")
        cfg["mount_strategy"] = RESERVE_METHOD
        witness = dict(epoch=time.time(), method=RESERVE_METHOD, primary_uuid=uid,
                       standby_uuid=cfg["standby_uuid"], records=counts, checkpoint=proof)
        save(state / "reservation-verified.json", witness)
        if not installed_fence(cfg):
            raise OSError("Supervisor validation failed")
        save(config, cfg)
        domain = "gui/" + str(os.getuid())
        result = launch("kickstart","-k",domain + "/app.ufo-files.field.catalog-failover")
        if result.returncode:
            raise OSError("Could not reload field recovery controller")
        return witness


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    print(json.dumps(arm(parser.parse_args().config)))
