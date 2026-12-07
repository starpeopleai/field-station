import json
import io
from contextlib import closing
from pathlib import Path
import sqlite3
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from catalog_copy import Copy, allowed
from catalog_cutover import pause_allowed, restore
from catalog_failover import Controller, attach, latest, route_radio_storage
from capacity_retention import save
from catalog_replica import schedule_root_reconciliation
from catalog_mount_guard import move_mount, RESERVE_METHOD


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.primary = self.home / "source"
        self.standby = self.home / "replica"
        self.buffer = self.home / "buffer"
        for root in (self.primary, self.standby, self.buffer):
            root.mkdir()
        self.cfg = dict(
            primary=str(self.primary),
            primary_uuid="primary",
            standby=str(self.standby),
            standby_uuid="replica",
            buffer=str(self.buffer),
            buffer_uuid="buffer",
            marker="station",
            state_dir=str(self.home),
            jobs={},
            resume_jobs=[],
        )
        (self.primary / ".field-station-volume").write_text("station")
        (self.standby / ".catalog-standby-id").write_text("replica")
        (self.buffer / ".field-spool-volume").write_text("spool")
        save(self.primary / "retention-policy.json", dict(volume_uuid="primary"))
        save(
            self.primary / "capture-storage-pool.json",
            dict(volumes=[dict(volume=str(self.buffer), identity="spool")]),
        )

    def test_volume_root_event_triggers_one_full_scan_and_keeps_child_events(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("CREATE TABLE changes(path TEXT PRIMARY KEY,seq INTEGER);"
                             "CREATE TABLE meta(key TEXT PRIMARY KEY,value INTEGER);"
                             "INSERT INTO changes VALUES ('',10),('sessions/a',11);")
            self.assertTrue(schedule_root_reconciliation(db))
            self.assertFalse(schedule_root_reconciliation(db))
            self.assertIsNotNone(db.execute("SELECT value FROM meta WHERE key='rescan'").fetchone())
            self.assertEqual(db.execute("SELECT path,seq FROM changes").fetchall(), [("sessions/a",11)])

    @patch("catalog_mount_guard.ctypes.CDLL")
    @patch("catalog_mount_guard.volume")
    def test_mount_move_rechecks_same_device_by_uuid(self, volume, libc):
        dest = self.home / "bound"
        info = dict(VolumeUUID="primary", DeviceIdentifier="disk7s1", MountPoint=str(self.primary))
        volume.side_effect = [info, dict(info, MountPoint=str(dest), DeviceIdentifier="disk9s1")]
        libc.return_value.renamex_np.return_value = 0
        with self.assertRaisesRegex(OSError, "verify moved mount"):
            move_mount(self.primary, dest, "primary")
        self.assertEqual([call.args for call in volume.call_args_list], [("primary",), ("primary",)])

    @patch("catalog_mount_guard.ctypes.CDLL")
    @patch("catalog_mount_guard.volume", return_value={"VolumeUUID": "different"})
    def test_mismatched_source_never_moves_mount(self, volume, libc):
        with self.assertRaisesRegex(OSError, "identity"):
            move_mount(self.primary, self.home / "bound", "primary")
        libc.assert_not_called()

    @patch("catalog_failover.attach")
    @patch("catalog_failover.quiesce")
    @patch("catalog_failover.reserved", return_value=False)
    def test_promotion_waits_for_reservation_before_detaching_replica(self, _reserved, quiesce, attach):
        self.cfg["mount_strategy"] = RESERVE_METHOD
        active = self.home / "promoting"
        save(active, dict(jobs={}, epoch=time.time(), checkpoint={}))
        with patch("catalog_failover.mounted", side_effect=lambda path, uid: uid == "buffer"):
            controller = Controller(self.cfg, fence=lambda _: True)
            self.assertEqual(controller.complete(active, self.home / "promoted"), "waiting_for_path_reservation")
            self.assertTrue((self.home / "reserve-request").is_file())
            controller.complete(active, self.home / "promoted")
        quiesce.assert_called_once()
        attach.assert_not_called()
        self.assertFalse((self.home / "promoted").exists())

    @unittest.skipUnless(sys.platform == "darwin", "APFS snapshot")
    @patch("catalog_copy.mounted", return_value=True)
    def test_appended_journal_is_retried_from_a_stable_revision(self, _):
        copy = Copy(self.cfg)
        rel = Path("retention/events.jsonl")
        source = self.primary / rel
        source.parent.mkdir()
        source.write_bytes(b"first\n")
        original = shutil.copyfileobj

        def append_during_read(reader, writer, size):
            original(reader, writer, size)
            if Path(reader.name) == source:
                with source.open("ab") as journal:
                    journal.write(b"second\n")

        with patch("catalog_copy.shutil.copyfileobj", side_effect=append_during_read):
            copy.visit(rel)
        self.assertEqual((self.standby / rel).read_bytes(), b"first\nsecond\n")
        self.assertFalse(list(self.primary.glob(".catalog-clone-*")))

    @patch("catalog_copy.mounted", return_value=True)
    def test_projection_preserves_wal_and_routes_new_media(self, _):
        cp = Copy(self.cfg)
        for name in ("capture-storage-pool.json", "retention-policy.json"):
            cp.visit(Path(name))
        self.assertFalse(
            json.loads((self.standby / "capture-storage-pool.json").read_bytes())["allow_primary_capture"]
        )
        self.assertEqual(
            json.loads((self.standby / "retention-policy.json").read_bytes())["volume_uuid"], "replica"
        )
        route_radio_storage(self.cfg, self.standby)
        for band in ("narrow", "wide"):
            self.assertTrue(
                (self.standby / "signal-spool" / band / "data").resolve().is_relative_to(self.buffer)
            )
        rel = Path("station-runtime/session-catalog.sqlite")
        (self.primary / rel.parent).mkdir()
        with closing(sqlite3.connect(self.primary / rel)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY)")
            writer.execute("INSERT INTO sessions VALUES(17)")
            writer.commit()
            cp.database(rel)
            with closing(sqlite3.connect(self.standby / rel)) as reader:
                self.assertEqual(reader.execute("SELECT id FROM sessions").fetchall(), [(17,)])

    @patch("catalog_copy.mounted", return_value=True)
    def test_links_cannot_point_back_or_write_through_an_unknown_volume(self, _):
        cp = Copy(self.cfg)
        for root in (self.primary, self.standby):
            (root / "capture-spool").mkdir()
        rel = Path("capture-spool/run-test")
        (self.primary / rel).symlink_to(self.primary / "sessions")
        cp.visit(rel)
        self.assertEqual((self.standby / rel).resolve(), self.standby / "sessions")
        with self.assertRaises(ValueError):
            cp.safe_parent(rel / "unexpected.json")
        (self.primary / rel).unlink()
        (self.primary / rel).symlink_to(self.home)
        cp.visit(rel)
        self.assertFalse((self.standby / rel).is_symlink())

    @patch("catalog_failover.mounted", return_value=True)
    def test_preexisting_standby_mount_checks_its_marker(self, _):
        (self.standby / ".catalog-standby-id").write_text("wrong")
        with self.assertRaisesRegex(OSError, "identity"):
            attach(self.cfg, True)

    def test_stale_database_blocks_promotion_even_when_file_checkpoint_is_fresh(self):
        save(
            self.home / "ready.json", dict(epoch=time.time(), sqlite_epoch=time.time() - 400, uuid="replica")
        )
        with self.assertRaisesRegex(ValueError, "window"):
            latest(self.cfg, time.time())

    @patch("catalog_cutover.restore_jobs")
    @patch("catalog_cutover.original", return_value=False)
    @patch("catalog_cutover.disk", return_value={})
    def test_interrupted_cutover_preserves_fence_when_original_is_gone(self, _disk, _original, resume):
        save(self.home / "maintenance", {})
        with self.assertRaisesRegex(OSError, "unavailable"):
            restore(self.cfg, dict(jobs={}))
        resume.assert_not_called()
        self.assertTrue((self.home / "maintenance").is_file())

    @patch("catalog_cutover.urllib.request.urlopen")
    def test_queued_model_training_holds_cutover(self, request):
        request.side_effect = [io.BytesIO(b'{"active":null}'), io.BytesIO(b'{"busy":true,"phase":"queued"}')]
        with self.assertRaisesRegex(ValueError, "training"):
            pause_allowed()

    def test_metadata_selection(self):
        self.assertTrue(allowed(Path("notifications/outbox/abc/event.json")))
        self.assertTrue(allowed(Path("uap-lab/archive-decisions/current/item.json")))
        self.assertFalse(allowed(Path("notifications/outbox/abc/original.mkv")))
        self.assertFalse(allowed(Path("capture-spool/run-test/segment-0001.ts")))
        self.assertFalse(allowed(Path("../external"), True))

    @patch("catalog_failover.disk_absent", return_value=False)
    @patch("catalog_failover.mounted", return_value=False)
    def test_present_unmounted_primary_never_promotes(self, _mounted, _inventory):
        result = Controller(self.cfg, fence=lambda _: True).tick()
        self.assertEqual(result, "primary_present_waiting_for_mount")
        self.assertFalse((self.home / "promoting").exists())


if __name__ == "__main__":
    unittest.main()
