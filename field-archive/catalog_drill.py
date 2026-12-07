"""Exercise catalog recovery using disposable APFS volumes and real application readers."""

import argparse
from contextlib import ExitStack
import json
import os
import plistlib
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

from capacity_retention import save
from catalog_copy import disk, mounted
from catalog_failover import Controller
from catalog_replica import run
from catalog_mount_guard import move_mount
from catalog_failover import jobs, launch, quiesce, install_standby_gate
from rehome_partial_session import rehome

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / "shared"), str(PROJECT / "capture-station")]
import session_catalog
import storage_pool


def command(*args):
    subprocess.run(args, check=True, capture_output=True, timeout=60)


def drill(production):
    state = Path(production["state_dir"])
    work = Path(tempfile.mkdtemp(prefix="drill-", dir=state))
    with ExitStack() as cleanup:
        tag = uuid.uuid4().hex[:10]
        label = "FieldDrill-" + tag
        root = Path("/Volumes") / label
        stage = work / "standby"
        buffer = work / "buffer"
        stage.mkdir()
        buffer.mkdir()

        def create(name, label, mountpoint):
            image = work / (name + ".sparsebundle")
            command(
                "hdiutil",
                "create",
                "-quiet",
                "-size",
                "4g",
                "-type",
                "SPARSEBUNDLE",
                "-fs",
                "APFS",
                "-volname",
                label,
                str(image),
            )
            args = ["hdiutil", "attach", "-quiet", "-nobrowse", "-owners", "on"]
            if mountpoint != root:
                args += ["-mountpoint", str(mountpoint)]
            command(*args, str(image))
            info = disk(mountpoint)
            if not mountpoint.is_mount() or info["VolumeName"] != label:
                raise OSError("Unexpected fixture mount")
            identity = info["VolumeUUID"]

            def release():
                info = disk(identity)
                if info.get("MountPoint"):
                    command("hdiutil", "detach", info["MountPoint"])

            cleanup.callback(release)
            return str(image), identity

        encrypted = work / "encrypted"
        encrypted.mkdir()
        _, encrypted_uuid = create("disk-key", label + "-encrypted", encrypted)
        subprocess.run(
            ["diskutil", "apfs", "encryptVolume", encrypted_uuid, "-user", "disk", "-stdinpassphrase"],
            input=os.urandom(24).hex().encode(), capture_output=True, check=True, timeout=60,
        )
        if not disk(encrypted_uuid).get("Encryption"):
            raise OSError("Disposable volume encryption was not enabled")
        alias = work / "encrypted-service-path"
        with (encrypted / "canary").open("w+") as live:
            live.write(tag)
            live.flush()
            os.fsync(live.fileno())
            move_mount(encrypted, alias, encrypted_uuid)
            live.seek(0)
            assert live.read() == tag and (alias / "canary").read_text() == tag
            info = disk(encrypted_uuid)
            assert info["MountPoint"] == str(alias) and info.get("Locked") is False
            move_mount(alias, encrypted, encrypted_uuid)
        primary_image, primary_uuid = create("primary", label, root)
        image, standby_uuid = create("replica", label, stage)
        _, buffer_uuid = create("buffer", label + "-buffer", buffer)
        marker = uuid.uuid4().hex
        (root / ".field-station-volume").write_text(marker)
        (stage / ".catalog-standby-id").write_text(standby_uuid)
        (buffer / ".field-spool-volume").write_text(tag)
        cfg = dict(
            primary=str(root),
            primary_uuid=primary_uuid,
            standby=str(stage),
            standby_uuid=standby_uuid,
            image=image,
            state_dir=str(work),
            marker=marker,
            buffer=str(buffer),
            buffer_uuid=buffer_uuid,
            jobs={},
            resume_jobs=[],
            failure_seconds=0,
        )
        for folder in ("sessions", "station-runtime", "capture-spool", "uap-lab/live", "retention"):
            (root / folder).mkdir(parents=True)
        save(
            root / "capture-storage-pool.json",
            dict(
                volumes=[dict(volume=str(buffer), identity=tag)],
                preferred_volume=str(buffer),
                minimum_free_bytes=1,
            ),
        )
        save(
            root / "retention-policy.json",
            dict(volume_uuid=primary_uuid, volume_marker=marker, storage_aliases={}),
        )
        save(root / "uap-lab/live/manual-sessions.json", [])
        sid = "20261206T010203Z-a1b2c3"
        os.environ["CAPTURE_SESSION_INDEX"] = str(root / "station-runtime/session-catalog.sqlite")
        (root / "sessions" / sid).mkdir()
        manifest = dict(spool_generation="before", state="completed")
        save(root / "sessions" / sid / "manifest.json", manifest)
        session_catalog.rebuild(root)
        detection = "station-runtime/detection-arrivals.sqlite"
        with sqlite3.connect(root / detection) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE arrivals(id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO arrivals VALUES(1)")
        (work / "catalog-events").symlink_to(state / "catalog-events")
        export_id = "20261206T040506Z-dadada"
        raw = storage_pool.allocate(root / "capture-spool", "run-f00")
        assert raw.resolve().is_relative_to(buffer)
        save(raw / "closed.json", {})
        save(
            raw / "events" / (export_id + ".json"),
            dict(session_id=export_id, generation=raw.name, kind="sustained_motion"),
        )
        segment = "segment-000000001.mkv"
        (raw / segment).write_bytes(b"original camera segment")
        old = root / "sessions" / export_id / "buffer-segments" / segment
        old.parent.mkdir(parents=True)
        old.write_bytes(b"unexpected")
        run(cfg, once=True)
        try:
            rehome(cfg, export_id, raw.name)
        except ValueError:
            pass
        else:
            raise AssertionError("Mismatched partial export was accepted")
        assert old.read_bytes() == b"unexpected"
        old.write_bytes(b"original camera")
        assert rehome(cfg, export_id, raw.name)["verified_files"] == 1
        assert old.samefile(raw / segment)
        db.execute("INSERT INTO arrivals VALUES(2)")
        db.commit()
        save(root / "uap-lab/live/manual-sessions.json", [dict(session_id=sid)])
        historical = root / "sessions" / sid / "operator-note.json"
        save(historical, dict(verified=True))
        run(cfg, once=True)
        db.close()
        # Both the physical relabel and its inverse must preserve the UUID and manifest.
        other = label + "-physical"

        def rename(name):
            command("diskutil", "renameVolume", primary_uuid, name)
            loc = Path("/Volumes") / name
            if not mounted(loc, primary_uuid) or not (loc / "sessions" / sid / "manifest.json").is_file():
                raise OSError("Rename rollback failed")
            return loc

        job_label = "app.starpeople.catalog-drill-" + tag
        job_path = work / (job_label + ".plist")
        child_file = work / "child-pid"
        child_code = (
            "import subprocess,time;from pathlib import Path;"
            "child=subprocess.Popen(['/bin/sleep','300'],start_new_session=True);"
            f"Path({str(child_file)!r}).write_text(str(child.pid));child.wait()"
        )
        job_path.write_bytes(
            plistlib.dumps(
                dict(Label=job_label, RunAtLoad=True, ProgramArguments=[sys.executable, "-c", child_code])
            )
        )
        domain = "gui/" + str(os.getuid())
        command("launchctl", "bootstrap", domain, str(job_path))
        cfg.update(jobs={job_label: str(job_path)}, resume_jobs=[job_label])

        def retire_fixture():
            quiesce(jobs(cfg))
            launch("enable", domain + "/" + job_label)

        cleanup.callback(retire_fixture)
        for _ in range(50):
            if child_file.is_file():
                break
            time.sleep(0.1)
        old_child = int(child_file.read_text())
        rename(other)
        rename(label)
        loc = rename(other)
        command("hdiutil", "detach", str(loc))
        fence = work / "lock"
        fence.touch()
        controller = Controller(cfg, fence=lambda _: True, lock=fence)
        cfg["buffer_uuid"] = "invalid"
        assert controller.tick() == "buffer_unavailable"
        cfg["buffer_uuid"] = buffer_uuid
        proof = json.loads((work / "ready.json").read_text())
        save(work / "ready.json", dict(proof, epoch=time.time() - 900))
        assert controller.tick() == "checkpoint_unavailable"
        save(work / "ready.json", proof)
        start = time.monotonic()
        assert controller.tick() == "standby_active"
        elapsed = round(time.monotonic() - start, 2)
        assert subprocess.run(["ps", "-p", str(old_child)], capture_output=True).returncode != 0
        assert old.resolve().is_relative_to(buffer)
        assert mounted(root, standby_uuid)
        radio = root / "signal-spool/narrow/data/drill.jsonl"
        radio.write_text('{"sample":1}\n')
        assert radio.resolve().is_relative_to(buffer)
        assert (root / "sessions" / sid / "operator-note.json").exists(), (
            "Historical event replay missed a catalog write"
        )
        assert session_catalog.lookup(root, "before") == [root / "sessions" / sid]
        assert json.loads((root / "uap-lab/live/manual-sessions.json").read_text()) == [dict(session_id=sid)]
        with sqlite3.connect(root / detection) as db:
            assert db.execute("SELECT count(*) FROM arrivals").fetchone() == (2,)
            db.execute("INSERT INTO arrivals VALUES(3)")
        db.close()
        new = "20261206T010204Z-c3b2a1"
        dest = root / "sessions" / new / "manifest.json"
        save(dest, dict(spool_generation="after"))
        session_catalog.register_manifest(dest, dict(spool_generation="after"))
        assert session_catalog.lookup(root, "after") == [dest.parent]
        raw = storage_pool.allocate(root / "capture-spool", "after")
        assert raw.resolve().is_relative_to(buffer) and raw.stat().st_dev == buffer.stat().st_dev
        # Reconnect the stale primary at its default physical name, then restart the controller.
        command("hdiutil", "attach", "-quiet", "-nobrowse", primary_image)
        assert mounted(loc, primary_uuid) and not (loc / "sessions" / new).exists()
        command("hdiutil", "detach", str(root))
        assert Controller(cfg, fence=lambda _: True, lock=fence).tick() == "standby_active"
        assert mounted(root, standby_uuid) and session_catalog.lookup(root, "after") == [dest.parent]
        # Exercise the actual persisted launch arguments against each disposable UUID.
        save(work / "config.json", cfg)
        gate_job = work / "gate-test.plist"
        gate_output = work / "gate-result"
        gate_job.write_bytes(plistlib.dumps(dict(Label=job_label, ProgramArguments=[
            sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(gate_output)])))
        install_standby_gate(cfg, job_label, gate_job)
        gate_args = plistlib.loads(gate_job.read_bytes())["ProgramArguments"]
        save(work / "config.json", dict(cfg, standby_uuid=primary_uuid))
        if subprocess.run(gate_args, capture_output=True).returncode == 0 or gate_output.exists():
            raise OSError("Launch gate accepted the wrong disk")
        save(work / "config.json", cfg)
        command(*gate_args)
        if not gate_output.is_file():
            raise OSError("Verified standby writer failed to start")
        assert (
            storage_pool.options(root / "capture-spool", dict(allow_primary_capture=False, volumes=[])) == []
        )
        result = dict(
            epoch=time.time(),
            primary_uuid=production["primary_uuid"],
            standby_uuid=production["standby_uuid"],
            result="passed",
            promotion_seconds=elapsed,
            checks=[
                "rename rollback",
                "encrypted mounted file survives rebind",
                "journal catch-up",
                "missing buffer held",
                "stale checkpoint held",
                "WAL rows",
                "session lookup",
                "new catalog writes",
                "capture allocated on buffer",
                "detached service child drained",
                "verified partial export recovered",
                "conflicting partial export held",
                "stale primary reconnected",
                "sticky restart",
                "standby launch gate",
            ],
        )
    shutil.rmtree(work)
    save(state / "drill.json", result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    print(json.dumps(drill(json.loads(p.parse_args().config.read_bytes()))))
