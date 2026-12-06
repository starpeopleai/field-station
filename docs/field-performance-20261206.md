# Field Station performance, December 6, 2026

The camera was capturing about 60 frames per second while recognition was reading an older capture generation. The field measurements below include concurrent capture, broadcast, and RF acquisition.

| Path | Before | After |
| --- | --- | --- |
| Recognition | 47.6 fps when first sampled, followed by a checkpoint stall lasting over four minutes | 74.1 fps over 49,069 frames, including checkpoint writes |
| Provisional queue | 3.07–3.87 seconds to reread 13,673 jobs | 0.97–1.06 seconds on repeated full listings. The deployed HTTP endpoint returned all jobs in 1.17 seconds on a repeat request. |
| Review-library cache | 248.0 MiB peak Python allocation during encoding | 0.9 MiB during encoding of the same 210,584 records |

## Recognition

A process sample during the stall showed SQLite's automatic WAL checkpoint waiting on disk reads and writes. The frame writer's bounded queue held 478 of 512 commands. The recognition LaunchAgent on the field Mac now sets `ProcessType` to `Interactive`. Preserve this setting on `app.ufo-files.field.recognition` when reinstalling the service. The writer still commits frame data and its recovery position together with SQLite's full synchronization.

If the writer fails while a caller is waiting for a later checkpoint, all waiting checkpoints now receive the exception. An injected disk-full failure confirmed that reopening the journal resumes at the last durable frame.

Use differences in `run_frames` and `updated_epoch` from the same worker run to measure throughput. Also check that `durable_sequence` advances and `latency_seconds` trends downward. The backlog counter covers the generation being analyzed. Camera frame timing and the age of the last analyzed image are separate measurements. Replaying identical 1080p frames with different OpenCV thread counts produced no consistent gain, so the deployed detector settings were retained.

## Dashboard and review storage

The provisional queue still enumerates all sessions. It reuses an unchanged document after checking its device, inode, size, modification time, and change time. Failed reads are retried. Complete listings from the old and new readers had the same SHA-256 digest. Cold reads still open all the source documents.

The library now encodes its JSON cache in batches of 512 rows. The cache and review leases publish through temporary files on the destination filesystem. A write or rename failure removes the partial file and preserves the preceding version. Verification covered every row of the production cache, an empty cache, concurrent temporary filenames, and disk-full error paths.
