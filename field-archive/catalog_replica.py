"""Continuously apply the field volume's durable change journal to its warm standby."""

import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import uuid

from capacity_retention import save
from catalog_copy import Copy, ROOT_FILES, SQLITES, TOP, allowed


class AlreadyRunning(Exception):
    pass


def discard(target):
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)


def reconcile(copy, rel):
    # Never follow a destination alias through to the live buffer during cleanup.
    copy.safe_parent(rel)
    src = copy.source / rel
    dst = copy.target / rel
    if not os.path.lexists(src):
        copy.check()
        if os.path.lexists(dst):
            discard(dst)
        return
    if src.is_symlink() or src.is_file():
        copy.visit(rel)
        return
    if not allowed(rel, True):
        return
    copy.visit(rel, recursive=False)
    source_names = set(os.listdir(src))
    for path in dst.iterdir():
        if path.name.startswith("."):
            continue
        if path.name not in source_names:
            copy.check()
            discard(path)
    for name in source_names:
        child = rel / name
        if allowed(child, True) or allowed(child):
            reconcile(copy, child)


def seed_tree(copy, rel, workers, report):
    fanout = {
        "sessions",
        "notifications/outbox",
        "uap-lab/videos",
        "uap-lab/provisional-queue",
        "retention/receipts",
        "retention/units",
        "review-training-staging/examples",
        "review-training-staging/history",
    }

    def copy_one(child):
        try:
            copy.visit(child)
        except FileNotFoundError:
            copy.check()
            if os.path.lexists(copy.source / child):
                raise
        except BlockingIOError:
            # Preserve a durable retry even when the initial event predates the journal.
            # A vanished mount must never publish a successful seed.
            copy.check()
            raise

    if (copy.source / rel).is_symlink() or not (copy.source / rel).is_dir():
        copy_one(rel)
        return
    copy.visit(rel, recursive=False)
    with os.scandir(copy.source / rel) as stream:
        if rel.as_posix() in fanout:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                batch = []
                seen = 0
                for item in stream:
                    batch.append(rel / item.name)
                    if len(batch) < 256:
                        continue
                    list(pool.map(copy_one, batch))
                    seen += len(batch)
                    batch.clear()
                    copy.check()
                    report(rel, seen)
                list(pool.map(copy_one, batch))
        else:
            for item in stream:
                child = rel / item.name
                if not (allowed(child, True) or allowed(child)):
                    continue
                if child.as_posix() in fanout or any(f.startswith(child.as_posix() + "/") for f in fanout):
                    seed_tree(copy, child, workers, report)
                else:
                    copy_one(child)


def schedule_root_reconciliation(db):
    # A mount rename can arrive as the watched root with a trailing slash.
    # It describes the tree, not a child file. Consume it only together with a
    # durable full reconciliation request so a crash cannot lose the change.
    with db:
        if db.execute("DELETE FROM changes WHERE path=''", ()).rowcount:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('rescan',?)", (time.time_ns(),))
            return True
    return False


def validate_catalog(root):
    checks = {
        "station-runtime/session-catalog.sqlite": "sessions",
        "station-runtime/detection-arrivals.sqlite": "arrivals",
    }
    for name, table in checks.items():
        with closing(sqlite3.connect((root / name).as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise ValueError(f"No saved records in {name}")
    if not isinstance(json.loads((root / "uap-lab/live/manual-sessions.json").read_bytes()), list):
        raise ValueError("Invalid manual recording index")
    if (
        json.loads((root / "capture-storage-pool.json").read_bytes()).get("allow_primary_capture")
        is not False
    ):
        raise ValueError("Unprotected capture pool on standby")


def journal_barrier(copy, db, ensure):
    # A newly observed source event proves the listener has replayed historical
    # events and reached this point. An idle or hung listener cannot renew freshness.
    name = ".catalog-pulse-" + uuid.uuid4().hex
    fd = os.open(copy.source, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if os.fstat(fd).st_dev != copy.srcdev:
            raise OSError("Source identity changed")
        created = time.time()
        pulse = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        os.close(pulse)
        while time.time() - created < 40:
            ensure()
            event = db.execute("SELECT seq FROM changes WHERE path=?", (name,)).fetchone()
            if event:
                return event[0], created
            time.sleep(0.25)
        raise TimeoutError("Catalog source journal failed its freshness probe")
    finally:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def run(cfg, once=False):
    state = Path(cfg["state_dir"])

    def suspended():
        return any((state / name).exists() for name in ("promoted", "promoting")) or (
            not once and (state / "maintenance").exists() and not (state / "freeze-request.json").is_file()
        )

    if suspended():
        return
    with (state / "replica.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunning() from exc
        if suspended():
            return
        copy = Copy(cfg)
        code = state / "catalog-events"
        proc = subprocess.Popen(
            [str(code), str(copy.source), str(state / "events.sqlite")], stdout=subprocess.PIPE, text=True
        )
        db = None
        try:
            if proc.stdout.readline().strip() != "ready":
                raise OSError("Catalog change journal failed to start")
            db = sqlite3.connect(state / "events.sqlite", timeout=15)
            status = state / "replica.json"

            def write(phase, **more):
                save(status, dict(epoch=time.time(), phase=phase, copied=copy.copied, **more))

            def meta(key):
                return db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()

            def mark(key, value):
                with db:
                    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, value))

            def ensure():
                if proc.poll() is not None:
                    raise OSError("Catalog change journal stopped")
                if suspended():
                    raise InterruptedError("Catalog promotion in progress")
                copy.check()

            ready = state / "ready.json"
            # macOS can omit file-level events produced while no listener was running.
            # A new listener always reconciles any previous projection before renewing it.
            if (
                meta("baseline")
                or db.execute("SELECT 1 FROM meta WHERE key LIKE 'seed:%' LIMIT 1").fetchone()
            ):
                mark("rescan", time.time_ns())
                ready.unlink(missing_ok=True)

            def flush_standby():
                subprocess.run([str(code), "--sync", str(copy.target)], check=True, timeout=60)

            signatures = {}
            while not suspended():
                ensure()
                schedule_root_reconciliation(db)
                if meta("rescan") or not meta("baseline"):
                    rescan = meta("rescan")
                    start = time.time()
                    if rescan:
                        ready.unlink(missing_ok=True)
                    generation = rescan[0] if rescan else -1
                    for name in sorted(ROOT_FILES):
                        if rescan and not os.path.lexists(copy.source / name):
                            copy.check()
                            discard(copy.target / name)
                        else:
                            copy.visit(Path(name))
                    order = [
                        "station-runtime",
                        "retention",
                        "review-training-staging",
                        "signal-spool",
                        "recognition-runtime",
                        "capture-spool",
                        "sessions",
                        "uap-lab",
                        "notifications",
                    ]
                    for top in order + sorted(TOP - set(order)):
                        ensure()
                        rel = Path(top)
                        if meta("seed:" + top) == (generation,):
                            continue
                        if not os.path.lexists(copy.source / rel):
                            if rescan:
                                copy.check()
                                discard(copy.target / rel)
                            continue
                        write("seeding", tree=top, started=start)
                        copy.seeding = True
                        copy.pruning = bool(rescan)
                        try:
                            seed_tree(
                                copy,
                                rel,
                                cfg.get("seed_workers", 8),
                                lambda tree, count: write(
                                    "seeding", tree=str(tree), processed=count, started=start
                                ),
                            )
                        finally:
                            copy.seeding = False
                            copy.pruning = False
                        flush_standby()
                        mark("seed:" + top, generation)
                    flush_standby()
                    with db:
                        db.execute("INSERT OR REPLACE INTO meta VALUES('baseline',1)")
                        if rescan:
                            db.execute("DELETE FROM meta WHERE key='rescan' AND value=?", rescan)
                    if meta("rescan"):
                        continue
                # Finish pending events up to a fixed cursor before marking a checkpoint.
                freeze = state / "freeze-request.json"
                request = json.loads(freeze.read_bytes()) if freeze.is_file() else None
                high, since = journal_barrier(copy, db, ensure)
                # Retention policy contains authoritative external alias registrations.
                copy.visit(Path("retention-policy.json"))
                for special in (
                    Path("uap-lab/live/manual-sessions.json"),
                    Path("capture-storage-pool.json"),
                    Path("recognition-runtime/partitions"),
                    *map(lambda p: Path("retention") / p.name, (copy.source / "retention").glob("*.jsonl")),
                ):
                    copy.visit(special, recursive=False)
                while True:
                    ensure()
                    rows = db.execute(
                        "SELECT path,seq FROM changes WHERE seq<=? ORDER BY seq LIMIT 512", (high,)
                    ).fetchall()
                    if not rows:
                        break
                    if any(name == "" for name, _ in rows):
                        schedule_root_reconciliation(db)
                        break
                    for name, seq in rows:
                        rel = Path(name)
                        clean = name.removesuffix("-wal").removesuffix("-shm")
                        if clean in SQLITES:
                            continue
                        if not (allowed(rel) or allowed(rel, True)):
                            continue
                        try:
                            copy.safe_parent(rel)
                        except ValueError:
                            if any(
                                (copy.target / p).is_symlink() or (copy.source / p).is_symlink()
                                for p in rel.parents
                            ):
                                continue
                            raise
                        if not (copy.target / rel.parent).exists():
                            ancestors = list(rel.parents)[:-1]
                            for parent in reversed(ancestors):
                                if not (copy.target / parent).exists() and (copy.source / parent).is_dir():
                                    copy.visit(parent, recursive=False)
                        if not os.path.lexists(copy.source / rel):
                            copy.check()
                            discard(copy.target / rel)
                        else:
                            # A newly created/renamed directory may already contain records.
                            if (copy.source / rel).is_dir() and not (copy.source / rel).is_symlink():
                                reconcile(copy, rel)
                            else:
                                copy.visit(rel, recursive=False)
                    with db:
                        db.executemany("DELETE FROM changes WHERE path=? AND seq=?", rows)
                if meta("rescan"):
                    continue
                # Include live WAL content even when a WAL receives no new vnode event.
                refreshed = meta("sqlite_epoch")
                if (
                    once
                    or request
                    or not signatures
                    or not refreshed
                    or time.time() - refreshed[0] >= 90
                    or not ready.exists()
                ):
                    snapshot_started = int(time.time())
                    for name in sorted(SQLITES):
                        src = copy.source / name
                        if src.is_file() and not src.is_symlink():

                            def stamp(p):
                                try:
                                    st = p.stat()
                                    return st.st_ino, st.st_mtime_ns, st.st_size
                                except FileNotFoundError:
                                    return None

                            sig = (stamp(src), stamp(src.with_name(src.name + "-wal")))
                            if sig != signatures.get(name):
                                copy.database(Path(name))
                                signatures[name] = sig
                        elif not os.path.lexists(src):
                            copy.check()
                            (copy.target / name).unlink(missing_ok=True)
                            signatures.pop(name, None)
                        else:
                            raise ValueError(f"Unexpected database link or type at {name}")
                    mark("sqlite_epoch", snapshot_started)
                ensure()
                required = [
                    "capture-storage-pool.json",
                    "retention-policy.json",
                    "uap-lab/live/manual-sessions.json",
                    "station-runtime/session-catalog.sqlite",
                    "station-runtime/detection-arrivals.sqlite",
                ]
                if not all((copy.target / p).is_file() and (copy.source / p).is_file() for p in required):
                    raise OSError("Incomplete standby catalog")
                # Checkpoint is published only after journal changes and SQLite snapshots.
                validate_catalog(copy.target)
                proof = dict(
                    epoch=since,
                    source_uuid=cfg["primary_uuid"],
                    worker_pid=os.getpid(),
                    projection_version=2,
                    cursor=high,
                    sqlite_epoch=meta("sqlite_epoch")[0],
                    uuid=cfg["standby_uuid"],
                )
                flush_standby()
                ensure()
                save(ready, proof)
                write("following", checkpoint=proof, pass_seconds=round(time.time() - since, 2))
                if request:
                    save(state / "freeze-complete.json", dict(token=request["token"], checkpoint=proof))
                if once:
                    return proof
                time.sleep(10)
        finally:
            if db is not None:
                db.close()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    cfg = json.loads(args.config.read_bytes())
    try:
        run(cfg, args.once)
    except AlreadyRunning:
        pass
    except Exception as exc:
        save(
            Path(cfg["state_dir"]) / "replica.json",
            dict(epoch=time.time(), phase="retry_pending", error=str(exc)),
        )
        raise
