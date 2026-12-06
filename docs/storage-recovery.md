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
