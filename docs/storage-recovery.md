# Offline-first field storage and recovery

Capture writes to local external storage first. Main-station replication and Internet Archive publication are independent retryable operations; neither is a prerequisite for recording offline.

## Protected data

Manual recordings are excluded from capacity eviction, negative-review cleanup, and backlog cleanup. Their original media and annotations remain accessible. Manual review reads the protected original directly, so moving its annotation workspace across drives does not require a hard link. Reviewed training frames and labels remain protected.

## Verified main-station handoff

`field_replica.py` runs on the main station. It prioritizes completed manual/reviewed sessions, then published models and automatic overflow archives. Transfers retain partial files and retry interrupted or changed files. Per-file SHA-256 receipts are written only after source and destination verification. There is no rsync deletion propagation.

After an automatic overflow archive is verified on main storage, `archive_handoff.py` verifies the private retrieval endpoint and the cached TAR checksum before releasing that field cache. Manual or unknown-origin sessions are refused. The original source data is not silently converted into a successful transfer after an error.

`archive_bridge.py` is a read-only authenticated server bound to main-station loopback. `archive_tunnel.py` establishes a loopback-only reverse SSH forward from the main station to the field station; run it under launchd with KeepAlive and a reconnect throttle. Credentials remain in private configuration outside Git. The field restore client downloads the indexed original and verifies its exact byte count and SHA-256 before publishing it locally. These endpoints are not exposed through the public/onion app.

## External spool relocation

Set `CAPTURE_SPOOL_VOLUME` and `CAPTURE_SPOOL_VOLUME_ID` only after a verified move. The volume must be mounted, its `.field-spool-volume` marker must match, and the resolved capture root must remain inside it. Missing storage prevents recording writes; constructing the preview buffer remains possible.

If preserving a canonical capture path through a symlink, register that exact relative path in `retention-policy.json` under `storage_aliases`, with `volume`, `target`, and `identity`. Completed capture generations may also be relocated individually and registered as `capture-spool/run-<id>`; the parent spool stays on the original volume. Symlinks below a registered alias and unregistered aliases remain rejected. Verify the entire copy and quiesce writers for final synchronization before changing paths. Never release the old copy based solely on rsync exit status.

## Interrupted capture recovery

A closed, checksum-verified final segment can contain encoded frames after its timestamp journal ended during disk exhaustion. Recognition records these as unavailable timestamps, preserves the original, and continues; it never invents timestamps or counts them as analyzed. Interior gaps and live recordings remain errors. Generation summaries report incomplete integrity and count missing frames once.

## Field drive handoff and background work

The capture pool reads `capture-storage-pool.json` from the field working volume. Set `rotation_free_bytes` to 32 GiB, `rotation_hysteresis_bytes` to 8 GiB and keep the 2 GiB minimum allocation floor. The camera can start the next generation on the other verified SSD when the current one reaches the rotation threshold. A manual recording keeps its current generation. If both drives are low, new generations can use the remaining emergency space. Re-entry to the preferred buffer also requires its configured free-space fraction. The working SSD still holds the station metadata and logical spool directory.

Set `background_reserve_gib` in the capture service's `run/storage-policy.json` to reserve space for capture and review writes during background processing. The station uses 16 GiB. H.264 playback remuxes budget for the full original plus container overhead. Failed conversions release their temporary output.

## Scheduled cleanup, archival and restore checks

- On the field Mac, run `field_housekeeping.py --config <config>` under a user LaunchAgent at login and every 300 seconds. The config specifies the working-volume `root` and `identity` from its marker, an internal `state_dir`, an absolute `ffprobe` path, `start_gib`, `target_gib`, `batch_gib` and `minimum_age_hours`. The station starts below 96 GiB free on each physical SSD, stops at 128 GiB and budgets 2 GiB per pass. It removes abandoned review-cache writes and playback derivatives at least 24 hours old with a readable native clip, after checking open files and the event build lock. Its `cleanup.json` records headroom, errors and released bytes. Raw footage remains under the existing acknowledgment and review retention jobs.
- On HQ, configure the capacity receiver with an internal `state_dir`, the `field_root`, and `additional_stores` entries containing an absolute mount, UUID and package root (keys `volume`, `uuid`, `root`). The station uses Archive first and Media for overflow, with a 64 GiB operating reserve per drive. Configure the bridge with those same package directories in `additional_roots` and set `direct` to true. Its original replica and session routes remain available. The receiver and protected replica share `io_lock_dir` to serialize writes to each physical archive device.
- The receiver verifies the full TAR against the field inventory and requests a checksum-checked readback through the field's private restore route before evicting an eligible original. A failed transfer, full destination or broken restore route leaves the source pending. In spare cycles it audits one historical package per 15 minutes, rechecking each at least monthly when queues and links permit. It records the result in `restore-drills.json` next to its status. Packages with a failed content audit lose their direct restore signature.
- The HQ protected replica runs every ten minutes with a separate 64 GiB reserve and an 8 MiB/s transfer limit. Completed manual sessions and published models receive per-file SHA-256 receipts. Mount checks, resumable transfers and independent field acquisition let the stations reconnect after an outage. The deployed worker uses copy-only mode and does not propagate deletes.

To recover an archived recognition database or another indexed member, run the following on the field Mac with a new output filename on a drive with sufficient space. The command verifies the manifest fingerprint and the complete member's size and SHA-256 before publishing the file.

```sh
python field-archive/restore_member.py PACKAGE_FINGERPRINT MEMBER_NAME OUTPUT_PATH
```

The field cleanup agent also snapshots the capture pool, retention rules, manual-session index, station settings and archive receipts to the other field SSD when configured with `snapshot_volume` and `snapshot_identity`. It refreshes the current UTC weekday slot every six hours and keeps seven daily slots. Each gzip TAR contains a SHA-256 inventory and is read back before atomic replacement. The private HQ replica can copy these slots with `snapshot_store` set to the same volume and marker identity. To recover settings, inspect a slot in an empty directory and verify its `checksums.json` before restoring selected files. A replacement SSD needs its own verified identity.

When one archive SSD is busy, new capacity packages prefer an idle eligible SSD. A transfer to a specific existing package or protected replica queues for that device's writer lock. The worker rechecks free space after admission.

## Live catalog failover on the field Mac

Native motion exports keep their video segments on the registered SSD that holds the capture generation. A station session points to that location, where the export and its original share the same video blocks. If an export requires a cross-volume copy, the exporter checks the remaining bytes and reserves 32 GiB on the destination. A deferred export retains its source for a later attempt.

To recover an unpublished partial export on the working SSD, run `rehome_partial_session.py --config CONFIG --session SESSION_ID --generation GENERATION` from `field-archive`. The tool requires the original closed generation on the verified buffer SSD. It compares each partial file with the surviving original before exchanging the session directory and recording the verified bytes in the internal recovery journal. Repeating the same command resumes an interrupted exchange.

The working SSD normally mounts at `/Volumes/UFO-Field-Working-Files`. A separate APFS sparse bundle on the Mac's internal SSD holds a writable catalog standby. The buffer SSD receives new camera generations and radio data during failover. A system LaunchDaemon prepares a read-only directory in `/Volumes` with a root-owned marker. The field service account owns the directory so it can explicitly mount the standby there.

The replica copies session manifests, the session and detection indexes, manual recording references, review decisions, event metadata, selected model and station settings, and archive receipts. It uses SQLite online backups for committed WAL transactions. The filesystem listener starts before the initial scan. A new listener or dropped events trigger reconciliation, including deletions. Each incremental checkpoint requires a new source event, a drained journal through that event, readable catalog rows, and a verified standby identity. The default SQLite refresh interval is 90 seconds. The default maximum accepted age for both the filesystem and SQLite checkpoints is five minutes.

After the primary UUID disappears from the physical inventory for 45 seconds, the controller checks the buffer and checkpoint, fences field writers, and remounts the standby at the permanent service path. Capture, the dashboard, the two RF receivers and the live broadcast are eligible to resume if they were previously loaded. Archive eviction, historical recognition and media-processing workers stay paused while their original sources are unavailable. Older clips and recognition partitions stored exclusively on the failed drive still require their separate media archives. After fencing the writers, the daemon checks the physical inventory and reserves the original service path by moving the prepared directory there. Disk Arbitration gives a returning same-name disk another path. The standby mounts over the reservation. On subsequent launches, recovered services check the standby and buffer UUIDs before opening their data. During failover their original launch definitions are saved in `standby-jobs` under the internal state directory.

### Installation and guarded cutover

1. Under the field account, create a private state directory at `~/ufo-field/storage-recovery/live-catalog` on the internal disk. Create a 64 GiB APFS sparse bundle there using the station's existing logical volume name. Attach it with an explicit `-mountpoint` at `standby` under the state directory. Record its volume UUID from `diskutil info -plist`. Write that exact UUID without a newline to its `.catalog-standby-id`.
2. Put the absolute paths and verified identities in the internal `config.json`. The keys are `primary`, `primary_uuid`, `standby`, `standby_uuid`, `image`, `state_dir`, `buffer`, `buffer_uuid`, and `marker` (the original logical station marker). `catalog_services.py --config CONFIG` compiles the local FSEvents listener and installs the login-domain replica and failover workers.
3. Install the supervisor from a trusted copy with local administrator authorization using `catalog_mount_guard.py install PRIMARY_UUID PERMANENT_PATH STATE_DIR --reserve-on-loss`. The daemon records the physical UUID and device identifier in `/Library/Application Support/StarPeopleCatalog/primary-observed.plist`. It records errors in `mount-error.plist`.
4. Run `catalog_drill.py --config CONFIG` on the field Mac. Disposable APFS volumes exercise physical loss, WAL recovery, application readers and writes, service fencing, the standby launch gate, stale checkpoints, missing buffer storage, and recovery across a controller restart.
5. With replication current, run `catalog_reservation.py --config CONFIG`. It tests both arrival orders using same-name disposable disks and the actual reserved directory. It compares live and standby catalog rows, samples, and the manual index before enabling the controller. The production SSD stays mounted. The activation receipt is `reservation-verified.json`.

### Checking and recovering the live catalog

Read `replica.json`, `ready.json`, and `controller.json` in the internal state directory. `armed` indicates a fresh checkpoint and verified mount protection. `standby_active` identifies a completed takeover. A conflicting mount, stale checkpoint, unavailable buffer, or unverified physical binding holds automatic promotion. Keep both copies intact while investigating a hold.

After a real takeover, preserve the promoted bundle and its newer records. Quiesce writers, reconcile post-failure sessions and catalog changes onto a replacement primary, verify archive and raw-buffer references, and validate catalog counts and an independent restore before changing write authority. Restore the original launch definitions for recovered services during that controlled failback. Retain the last working recovery point until the replacement has its own verified standby.
