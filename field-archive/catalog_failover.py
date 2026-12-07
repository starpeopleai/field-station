"""Arbitrate the primary and warm catalog mounts. Promotion is durable and one-way."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time

from capacity_retention import save
from catalog_copy import disk, mounted
from catalog_mount_guard import SYSTEM, BINDING, PHYSICAL_NAME, RESERVE_METHOD, reserved, reserve_path


def installed_fence(cfg):
    try:
        binding = plistlib.loads(BINDING.read_bytes())
        state = Path(cfg["state_dir"])
        if cfg.get("mount_strategy") == RESERVE_METHOD:
            witness = json.loads((state / "reservation-verified.json").read_bytes())
            method_ok = (binding.get("mount_method") == RESERVE_METHOD
                         and witness.get("method") == RESERVE_METHOD and witness.get("standby_uuid") == cfg["standby_uuid"])
        else:
            witness = json.loads((state / "binding-verified.json").read_bytes())
            method_ok = binding.get("mount_method") != RESERVE_METHOD and witness["physical_name"] == PHYSICAL_NAME
        return (
            BINDING.stat().st_uid == 0
            and binding["primary_uuid"] == cfg["primary_uuid"]
            and binding["primary"] == cfg["primary"]
            and binding["state_dir"] == cfg["state_dir"]
            and binding["physical_name"] == PHYSICAL_NAME
            and witness["primary_uuid"] == cfg["primary_uuid"]
            and method_ok
            and (SYSTEM / "mount.lock").stat().st_uid == 0
            and subprocess.run(
                ["launchctl", "print", "system/app.starpeople.catalog-primary-mount"],
                capture_output=True,
                timeout=8,
            ).returncode
            == 0
        )
    except (OSError, ValueError, KeyError):
        return False


def disk_absent(identity):
    result = subprocess.run(
        ["/usr/sbin/diskutil", "apfs", "list", "-plist"], capture_output=True, check=True, timeout=20
    )
    containers = plistlib.loads(result.stdout)["Containers"]
    volumes = [v.get("APFSVolumeUUID") for c in containers for v in c["Volumes"]]
    if not volumes or any(v is None for v in volumes):
        raise OSError("Incomplete physical volume inventory")
    return identity not in volumes


def attach(cfg, stage):
    dest = Path(cfg["standby"] if stage else cfg["primary"])
    if mounted(dest, cfg["standby_uuid"]):
        if (dest / ".catalog-standby-id").read_text() != cfg["standby_uuid"]:
            raise OSError("Wrong standby identity")
        return
    reservation = not stage and cfg.get("mount_strategy") == RESERVE_METHOD
    if reservation and not reserved(dest, cfg["primary_uuid"]):
        raise OSError("Permanent standby reservation unavailable")
    if dest.is_mount() or dest.is_symlink() or (not reservation and dest.exists() and any(dest.iterdir())):
        raise OSError("Catalog mount point is occupied")
    known = disk(cfg["standby_uuid"])
    if known.get("MountPoint"):
        raise OSError("Standby is already mounted elsewhere")
    args = ["/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", "-owners", "on"]
    if stage:
        dest.mkdir(exist_ok=True)
    if stage or dest.exists():
        args += ["-mountpoint", str(dest)]
    subprocess.run([*args, cfg["image"]], check=True, timeout=60)
    if (
        not mounted(dest, cfg["standby_uuid"])
        or (dest / ".catalog-standby-id").read_text() != cfg["standby_uuid"]
    ):
        raise OSError("Standby mounted at an unexpected location")


def route_radio_storage(cfg, root):
    buffer = Path(cfg["buffer"])
    pool = json.loads((root / "capture-storage-pool.json").read_bytes())
    marker = (buffer / ".field-spool-volume").read_text().strip()
    if not any(row.get("volume") == str(buffer) and row.get("identity") == marker for row in pool["volumes"]):
        raise ValueError("Radio storage buffer is not registered")
    for band in ("narrow", "wide"):
        parent = root / "signal-spool" / band
        if parent.is_symlink() or (root / "signal-spool").is_symlink():
            raise ValueError("Invalid radio spool")
        parent.mkdir(parents=True, exist_ok=True)
        for stream in ("data", "significant"):
            dest = buffer / "field-hot" / "catalog-failover" / cfg["standby_uuid"] / band / stream
            if dest.resolve() != dest:
                raise ValueError("Unexpected radio storage alias")
            dest.mkdir(parents=True, exist_ok=True)
            link = parent / stream
            if link.is_symlink() and os.readlink(link) == str(dest):
                continue
            if os.path.lexists(link):
                raise ValueError("Radio spool contains existing data")
            link.symlink_to(dest, target_is_directory=True)


def launch(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=60)


def processes():
    rows = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid=,uid=,state=,lstart="], text=True)
    table = {}
    for row in rows.splitlines():
        fields = row.split(None, 4)
        if len(fields) == 5 and fields[2] == str(os.getuid()) and not fields[3].startswith("Z"):
            table[int(fields[0])] = (int(fields[1]), fields[4])
    return table


def descendants(job, table):
    match = re.search(rb"^\s*pid = (\d+)", job.stdout, re.MULTILINE)
    if not match:
        return {}
    pending = [int(match[1])]
    found = {}
    while pending:
        parent = pending.pop()
        for pid, (ppid, started) in table.items():
            if ppid == parent and pid not in found:
                found[pid] = started
                pending.append(pid)
    return found


def drain_children(tracked):
    if not tracked:
        return

    def remaining():
        table = processes()
        return {
            int(pid) for pid, started in tracked.items() if table.get(int(pid), (None, None))[1] == started
        }

    for sig, grace in ((signal.SIGTERM, 12), (signal.SIGKILL, 3)):
        for pid in remaining():
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + grace
        while remaining() and time.monotonic() < deadline:
            time.sleep(0.25)
        if not remaining():
            return
    raise OSError("Previously supervised field workers are still running")


def bootstrap(domain, name, path):
    deadline = time.monotonic() + 15
    while launch("print", domain + "/" + name).returncode:
        if not launch("bootstrap", domain, path).returncode:
            return
        if time.monotonic() >= deadline:
            raise OSError("Could not load " + name)
        time.sleep(0.5)


def jobs(cfg):
    domain = "gui/" + str(os.getuid())
    report = launch("print-disabled", domain)
    if report.returncode:
        raise OSError("Cannot establish launchd state")
    disabled = set(re.findall(r'"([^"]+)"\s*=>\s*(?:true|disabled)', report.stdout.decode()))
    plan = {}
    table = processes() if cfg["jobs"] else {}
    for name, filename in cfg["jobs"].items():
        if name in disabled:
            continue
        job = launch("print", domain + "/" + name)
        plan[name] = dict(path=filename, loaded=job.returncode == 0, children=descendants(job, table))
    return plan


def quiesce(plan):
    domain = "gui/" + str(os.getuid())
    for name in plan:
        if launch("disable", domain + "/" + name).returncode:
            raise OSError("Could not fence " + name)
    tracked = {}
    table = processes() if plan else {}
    for name, item in plan.items():
        tracked.update(item.get("children", {}))
        job = launch("print", domain + "/" + name)
        if job.returncode == 0:
            tracked.update(descendants(job, table))
            launch("bootout", domain + "/" + name)
            deadline = time.monotonic() + 12
            while launch("print", domain + "/" + name).returncode == 0:
                if time.monotonic() >= deadline:
                    raise OSError("Still running: " + name)
                time.sleep(0.25)
    drain_children(tracked)


def resume(cfg, plan):
    domain = "gui/" + str(os.getuid())
    for name in cfg["resume_jobs"]:
        item = plan.get(name)
        if not item or not item["loaded"]:
            continue
        if cfg.get("mount_strategy") == RESERVE_METHOD:
            install_standby_gate(cfg, name, Path(item["path"]))
        if launch("enable", domain + "/" + name).returncode:
            raise OSError("Could not enable " + name)
        bootstrap(domain, name, item["path"])


def install_standby_gate(cfg, name, path):
    """Persist the disk check in the login job before enabling it after promotion."""
    state = Path(cfg["state_dir"])
    job = plistlib.loads(path.read_bytes())
    gate = [sys.executable, str(Path(__file__).resolve()), "--standby-job", str(state / "config.json"), "--"]
    if job["Label"] != name:
        raise ValueError("Unexpected launch agent identity")
    if job["ProgramArguments"][:len(gate)] == gate:
        return
    logs = state / "standby-jobs"
    logs.mkdir(exist_ok=True)
    backup = logs / (name + ".original.plist")
    if not backup.exists():
        pending = backup.with_suffix(".new")
        pending.write_bytes(path.read_bytes())
        pending.replace(backup)
    if "Program" in job:
        raise ValueError("Unsupported explicit launch agent executable")
    job["ProgramArguments"] = [*gate, *job["ProgramArguments"]]
    temp = path.with_suffix(".standby-new")
    temp.write_bytes(plistlib.dumps(job))
    temp.replace(path)


def standby_job(config, args):
    cfg = json.loads(config.read_bytes())
    root = Path(cfg["primary"])
    if (not (Path(cfg["state_dir"]) / "promoted").is_file()
            or not mounted(root, cfg["standby_uuid"])
            or (root / ".catalog-standby-id").read_text() != cfg["standby_uuid"]
            or not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"])):
        raise SystemExit("Waiting for verified standby and buffer")
    os.execv(args[0], args)


def latest(cfg, at):
    state = Path(cfg["state_dir"])
    proof = json.loads((state / "ready.json").read_bytes())
    if proof.get("uuid") != cfg["standby_uuid"]:
        raise ValueError("Checkpoint belongs to a different standby")
    if max(proof["epoch"], proof["sqlite_epoch"]) > time.time() + 5:
        raise ValueError("Invalid checkpoint clock")
    if min(proof["epoch"], proof["sqlite_epoch"]) < at - cfg.get("max_lag_seconds", 300):
        raise ValueError("Standby checkpoint is outside the recovery window")
    return proof


class Controller:
    def __init__(self, cfg, fence=installed_fence, lock=None):
        self.cfg = cfg
        self.state = Path(cfg["state_dir"])
        self.fence = fence
        self.lock = lock or SYSTEM / "mount.lock"
        self.missing_since = None
        self.last_state = None
        self.last_report = 0
        self.services_resumed = False

    def report(self, phase, **details):
        now = time.time()
        if self.last_state != phase or now - self.last_report >= 30:
            save(self.state / "controller.json", dict(epoch=now, phase=phase, **details))
            self.last_state = phase
            self.last_report = now
        return phase

    def tick(self):
        cfg = self.cfg
        primary = Path(cfg["primary"])
        promoting = self.state / "promoting"
        promoted = self.state / "promoted"
        if (self.state / "cutover-pending.json").exists():
            from catalog_cutover import recover_if_idle

            return self.report(recover_if_idle(cfg))
        if (self.state / "maintenance").exists():
            return self.report("controlled_maintenance")
        if promoted.exists() or promoting.exists():
            if not self.fence(cfg):
                return self.report("fence_unavailable")
            with self.lock.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return self.complete(promoting, promoted)
        if mounted(primary, cfg["primary_uuid"]):
            self.missing_since = None
            attach(cfg, True)
            witness = self.state / "binding-verified.json"
            if witness.exists() and disk(primary).get("VolumeName") != PHYSICAL_NAME:
                witness.unlink()
            if not self.fence(cfg):
                return self.report("replicating_without_mount_fence")
            if cfg.get("mount_strategy") == RESERVE_METHOD and not reserved(reserve_path(cfg["primary_uuid"]),cfg["primary_uuid"]):
                return self.report("reservation_unavailable")
            if not (self.state / "ready.json").is_file():
                return self.report("seeding")
            try:
                proof = latest(cfg, time.time())
            except ValueError as exc:
                return self.report("standby_lagging", error=str(exc))
            return self.report("armed", checkpoint=proof)
        if primary.is_mount():
            return self.report("unexpected_volume")
        if not self.fence(cfg):
            return self.report("fence_unavailable")
        if not disk_absent(cfg["primary_uuid"]):
            self.missing_since = None
            return self.report("primary_present_waiting_for_mount")
        now = time.time()
        self.missing_since = self.missing_since or now
        if now - self.missing_since < cfg.get("failure_seconds", 45):
            return self.report("confirming_primary_loss")
        if not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"]):
            return self.report("buffer_unavailable")
        attach(cfg, True)
        try:
            proof = latest(cfg, self.missing_since)
        except (ValueError, OSError) as exc:
            return self.report("checkpoint_unavailable", error=str(exc))
        with self.lock.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if primary.is_mount() or not disk_absent(cfg["primary_uuid"]):
                return self.report("primary_reappeared")
            if (self.state / "maintenance").exists():
                return self.report("controlled_maintenance")
            plan = jobs(cfg)
            save(promoting, dict(epoch=now, checkpoint=proof, jobs=plan))
            return self.complete(promoting, promoted)

    def complete(self, promoting, promoted):
        cfg = self.cfg
        primary = Path(cfg["primary"])
        stage = Path(cfg["standby"])
        if primary.is_mount() and not mounted(primary, cfg["standby_uuid"]):
            return self.report("conflicting_volume_held")
        if not mounted(Path(cfg["buffer"]), cfg["buffer_uuid"]):
            return self.report("buffer_unavailable")
        record = json.loads((promoted if promoted.exists() else promoting).read_bytes())
        if promoting.exists():
            if cfg.get("mount_strategy") == RESERVE_METHOD:
                request = self.state / "reserve-request"
                if not request.exists():
                    quiesce(record["jobs"])
                    save(request, dict(epoch=time.time(), uuid=cfg["primary_uuid"]))
                if not mounted(primary, cfg["standby_uuid"]) and not reserved(primary,cfg["primary_uuid"]):
                    return self.report("waiting_for_path_reservation")
            else:
                quiesce(record["jobs"])
        if mounted(stage, cfg["standby_uuid"]):
            # No live filesystem is detached. Only our positively identified staged image.
            subprocess.run(["/usr/bin/hdiutil", "detach", str(stage)], check=True, timeout=60)
        attach(cfg, False)
        if (primary / ".field-station-volume").read_text().strip() != cfg["marker"]:
            raise ValueError("Wrong logical station marker")
        if promoting.exists() or self.last_state != "standby_active":
            route_radio_storage(cfg, primary)
        if promoting.exists():
            promoting.replace(promoted)
            fd = os.open(self.state, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if not self.services_resumed:
            resume(cfg, record["jobs"])
            self.services_resumed = True
        return self.report("standby_active", checkpoint=record["checkpoint"], promoted_epoch=record["epoch"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--standby-job"] and len(sys.argv) >= 5 and sys.argv[3] == "--":
        standby_job(Path(sys.argv[2]), sys.argv[4:])
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    cfg = json.loads(p.parse_args().config.read_bytes())
    state = Path(cfg["state_dir"])
    with (state / "controller.lock").open("a") as worker:
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        controller = Controller(cfg)
        while True:
            try:
                controller.tick()
            except Exception as exc:
                controller.report("retry_pending", error=str(exc))
            time.sleep(5)
