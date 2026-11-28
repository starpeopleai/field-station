# UFO Files Field Station

Station software for camera capture, RF spectrum collection, native-frame analysis, review, and evidence replication. Imported from the working Apple Silicon station, including the `latency-policy-vectorized-v2` analysis changes.

## Frame classification

Review detections offers **Anomalous** and **Not Anomalous**. Select a frame or its checkbox, then Shift-click another frame to select the inclusive range. The selection bar applies either category to every selected frame. Clear selection or Escape clears the selection; individual card buttons still save one frame immediately. Each bulk save is retained locally and retried until the station confirms it. Undo reverses the most recently confirmed frame.

Existing reviewed aircraft, birds, insects, clouds, stars, satellites, vehicles, drones, balloons, and other animals map to Not Anomalous. Original review labels remain available in provenance; unknown and retired structure/landscape labels do not become negative examples. Training compares binary candidate decisions against the incumbent's decisions projected into the same two categories, with the existing held-out nonregression checks. Historical metrics with complete predictions are recomputed for this view while retaining their original metrics and release decisions.

## Components

| Directory | Responsibility |
| --- | --- |
| `capture-station/` | Camera capture, durable recording spool, review, archive policy |
| `uap-lab/` | Native motion analysis, labeling, temporal models, model publication |
| `uap-lab/recognition/` | Tracking, Core ML crop classification, checkpointing, event ownership |
| `signals/` | HackRF sweep collection, aggregation, spectrum display |
| `field-archive/` | Verified evidence replication and receiving |
| `config/` | Example configuration without credentials or station identifiers |

Current Core ML model releases live in [anomaly-vision-model](https://github.com/starpeopleai/anomaly-vision-model). Published RF data lives in [signals](https://github.com/starpeopleai/signals).

## Apple Silicon setup

### Narrow RF antenna

Connect the **RTL-SDR Blog Active L-Band 1525–1660 Inmarsat to Iridium Patch Antenna Set** to the narrow HackRF receive input. Aim the patch toward the sky with a clear view. Its built-in amplifier requires 3.3–5 V bias-tee power. Verify the receive-chain power arrangement before enabling a bias tee, and use a single power source. Use this active patch for reception only.

The station sweeps 1525–1660 MHz. The default waterfall shows a fixed 60-second window at nine spectrum lines per second. Each frequency bin uses the mean linear power of the measurements in that time slot, displayed on the −80 to −40 receiver dB scale. When several measured cells share a display pixel, the pixel shows the strongest cell. An edge mark indicates a missing interval. Individual sweeps, one-second average power, and peak power are available in the expanded internal camera overlay. [Manufacturer’s antenna specifications](https://www.rtl-sdr.com/product/rtl-sdr-blog-l-band-1525-1637-inmarsat-to-iridium-patch-antenna-set/)

Use macOS, Python 3.13, Xcode command-line tools, FFmpeg/FFprobe with AVFoundation and VideoToolbox, and HackRF tools for RF collection. Install these system dependencies before creating the Python environment:

```sh
python3.13 -m venv venv
venv/bin/python -m pip install -r requirements.txt
swiftc uap-lab/recognition/crop_worker.swift -o uap-lab/recognition/crop_worker
swiftc uap-lab/recognition/compile_model.swift -o uap-lab/recognition/compile_model
cp config/environment.example.json environment.json
cp config/services.example.json services.json
cp config/recognition.example.json uap-lab/recognition/config.json
```

Edit the copied configuration: replace all example paths, select the camera device and receiver serials, and set the external volume marker. `CAPTURE_VOLUME_ID` must match the contents of `.field-station-volume` on the mounted capture disk. The runner waits for that exact mounted volume before starting a service. Give the process camera and removable-volume access in macOS.

Recognition needs a separately provisioned compatible Core ML model, its classification policy, and optionally the active temporal model. The example paths deliberately do not point to bundled models. A template-matching model from the publication repo is not interchangeable with the Core ML crop classifier. Compile an available `.mlmodel` with `uap-lab/recognition/compile_model INPUT OUTPUT.mlmodelc`, then set the model, policy, and worker paths in the recognition configuration.

Run a configured role from the repository root:

```sh
venv/bin/python service_runner.py capture
# In separate processes: web, lab, native, recognition, rf, rf-wide,
# rf-aggregate, spectrum. Configure only the services your station supports.
```

For unattended operation, configure a per-user LaunchAgent for each role with absolute paths to `venv/bin/python`, `service_runner.py`, and the role argument, a repository working directory, `RunAtLoad`, and `KeepAlive`. Keep LaunchAgent files and machine configuration outside Git. Capture controls use port 8090. The persistent web gateway serves the current interface on 8091 and forwards to the lab on loopback port 8092. Start both `web` and `lab`: the gateway supplies `/api/service-status` and preserves the page during lab restarts. Use a trusted private network.

Archive sync additionally requires the station-specific SSH transport helpers in `private/` and a configured receiver. Those credentials and helpers are not bundled; do not enable `archive-sync` until that transport is provisioned. The receiver implementation is `field-archive/archive_receiver.py`. Existing Linux/Pi instructions in component READMEs describe the earlier deployment and are not the Apple Silicon installation procedure.

## Tests

```sh
PYTHON="$PWD/venv/bin/python" sh scripts/test.sh
```

CI runs recognition, evidence-transfer, and review-alignment regression tests and builds the Swift crop worker on macOS. The native decoder parity test is opt-in: set `FIELD_TEST_NATIVE_SEGMENTS` to colon-separated paths of 1080p native recordings (more than 175 total frames). It requires VideoToolbox hardware decoding. Other component tests are included alongside their modules; some need FFmpeg or device-specific fixtures.

## Analysis and data policy

All native frames and motion observations enter tracking. Proposals below the model's minimum native size retain observations but receive no fabricated classifier scores. Vectorized association, batched temporal features, and faster checkpoint serialization reduce latency. Classification suggestions do not establish an anomalous event or scientific qualification.

A two-minute validation on the original station after the startup reset measured 0.6–1.2 seconds of latency, a queue of 0–42 frames, and 14,387 consecutive committed frames. These are deployment measurements, not a throughput guarantee for other cameras or workloads.

Credentials, recordings, databases, runtime logs, training datasets, and machine configuration are excluded from Git. The one-time user-authorized startup backlog deletion is not an automatic deployment step. Preserve analyzed data and reviewed evidence when updating software.

## Source provenance

`docs/imported-source-sha256.json` records the imported source hashes before repository portability and test-fixture changes. The running station remains on its deployed files; this initial publication does not restart services or change capture. Future deployment should record the Git commit alongside the station configuration.

## Email alerts through Apple Mail and Proton Bridge

Add the sender address to Apple Mail through Proton Bridge on the logged-in station user. Run the sender as a user LaunchAgent in that desktop session and allow its macOS Mail automation prompt. Launching Mail from an SSH session can open a read-only instance; the sender needs the configured desktop instance.

Copy `config/email-alerts.example.json` to `notifications/config.json` and set sender, recipient, and outbox. In the private recognition configuration, set `alert_outbox` to the same directory and `alert_not_before_epoch` to the activation Unix timestamp to avoid alerts for old backlog. Add a service role for `venv/bin/python notifications/mail_alerts.py --config notifications/config.json` using absolute paths; the volume-checking `service_runner.py` can run this role like other station services.

The existing classifier threshold determines anomalous candidates (no lowering of the threshold). A single classified anomalous frame is sufficient to queue an email; there is no minimum duration or observation count. Nearby repeats are grouped spatially across changing proposal IDs. Each spatial detection episode generates one notification, with durable duplicate suppression across restarts. Distinct objects have no shared cooldown or hourly/daily quota. The message identifies the candidate as model-flagged and unconfirmed, includes detection time, source frame, track, model score, and native object bounds, and attaches two PNGs: the uncropped native-resolution frame with a visible padded bounding box, and an object crop enlarged to at least 1024 pixels on its longest side using bicubic smoothing. Enlargement adds no detail. The unmarked native crop is retained separately for training. Unknown and ordinary-object labels do not trigger email. Human review is not required for these candidate alerts; they are separate from the confirmed-anomaly public archive policy.

The sender has no hourly or daily send limit and does not expire valid alerts because delivery was delayed. Legacy cancelled flood entries remain retired. The outbox is durable. Mail runs in a separate process, so delivery delays do not wait on analysis. Sender configuration failures retry before submission. A timeout or restart during submission leaves an uncertain receipt that requires checking Mail Sent/Outbox before a retry, preventing blind duplicate sends. `accepted_by_mail` means Mail accepted the outgoing message, not independently verified inbox delivery. Health is recorded in `sender-status.json`; per-event results are in `delivery.json`. Keep the outbox outside Git.

## Recovery after abrupt capture shutdown

Before advancing to the next capture generation, the journal verifies the checksum and decodes the final indexed segment to confirm every finalized frame was analyzed. If a reboot left additional delivered frames outside that finalized index, it records the exact unavailable tail in `capture-tail-unavailable.json`, marks the old generation's integrity false, retains partial files, and resumes the next generation. It never counts that tail as analyzed.

## Review by email reply

Reply `yes` (or `yes.`) to label the pictured object anomalous. Reply with the category alone—`insect`, `airplane`, `bird`, `cloud`, `tree`, `balloon`, `star`, `satellite`, `shooting star`, `drone`, `other animal`, or `unknown`—to correct its class. Prefixing the category with `no` still works. `plane`, `aircraft`, `bug`, `stars`, `satellites`, `shooting stars`, `meteor`, and `meteors` are accepted aliases. Star labels are preserved for training; adding a live detector class still requires independent recording coverage and validation. New classes awaiting that coverage are deferred in candidate datasets without deleting their reviews or blocking updates to existing classes. `no` alone records a binary negative without inventing a class. Only the first nonempty line is interpreted; ambiguous text does not produce training labels.

The sender service polls matching replies once per minute when `lab_data` is configured. It requires the configured recipient's exact address, a known sent alert identifier, and an In-Reply-To/References match to the sent message. Test messages, unsent events, mismatched senders, and explicit failed email authentication are ignored. It does not mark mail read or delete messages.

Reviews retain the original native crop, source generation/frame/bounds, crop checksum, and message-level audit history under `uap-lab/email-reviews/`. Newer replies can correct earlier labels; repeated polling does not duplicate examples. Explicit class labels are consumed by the lab appearance trainer and the candidate dataset builder. Generation grouping is retained to prevent train/test leakage. Bare negative replies are retained as binary supervision, not mislabeled as an arbitrary ordinary object. Training data updates do not automatically replace a live model without its existing evaluation workflow.

A one-time updated alert explicitly requested by the operator can be sent through `requested_update_event` in private configuration. Its separate durable receipt prevents repeats; it does not duplicate an already accepted requested update.

## Video review link

Set `review_base_url` in private notification configuration to the station's private lab URL (port 8091). Emails include `/email-review?id=...`. The page plays the surrounding source clip, supports scrubbing and frame stepping, and lets the owner add multiple labeled objects to any number of frames. Each annotation retains its own ID, exact frame, native crop, box, and label. The saved list supports jumping to, editing, or removing individual annotations; removing excludes the example from training while preserving its audit history. POST requests use the lab's existing token and same-origin checks. Backend validation extracts the selected frame itself; it never trusts a browser-supplied replacement image.

The full-frame attachment's visible box, enlarged attachment, and native email-training crop all use exactly the same review rectangle. A clean full source frame is preserved. The original detector bounds remain separate metadata. Video clips copy the surrounding source streams without re-encoding, then verify decoded frame fingerprints against every selected original frame and retain a native-source timestamp map. Web reviews save the exact selected frame's crop and append audit history alongside email replies. Changes to the reviewed region use a new alert identifier, so replies to earlier alerts cannot silently label a different image.

## Automatic retention

Run `field-archive/retention.py --config <private-config> --apply` every five minutes using a launch agent; omit `--apply` for an audited dry run. Start with `config/retention.example.json`. The worker checks the mounted volume UUID and takes a singleton lock. Replace the former human-review-only cleanup agent rather than running both.

Completed provisional sessions expire automatically only when durable native recognition covers every recorded frame with one model and no anomalous or uncertain eligible detections. Below-minimum-size proposals remain recorded but do not count as classifiable candidates. Completed human-negative reviews also qualify. Manual recordings, active jobs, incomplete analysis, confirmed anomalies, positive/uncertain human labels (including email/web review), and all annotated training sources/crops remain protected. A negative reply about one object does not erase unrelated objects or an entire session. Expiration removes session media and unreviewed duplicate playback/source files, keeps metadata and deletion receipts, and removes expired clips from intake and the review queue. Partial deletions resume from durable receipts.

Set `spool_retention_seconds` to `3600` in the recording volume's `retention-policy.json` to retain a one-hour raw buffer. The native retention worker still requires processor acknowledgements and protects unexported event windows. Saved event recordings remain independent. Previously sent and pending email detections get checksum-verified native context under `notifications/evidence/` before their spool segments can expire. Frame timing records remain available. Default installations without that explicit policy retain 24 hours. Unknown or anomalous footage is not silently discarded to satisfy a disk quota; disk-pressure capture pauses resume automatically once space returns.

## Automatic retraining

`uap-lab/auto_training/controller.py --config <private-config>` runs every 60 seconds on the processing Mac. One new or corrected usable review changes the snapshot and starts a candidate; there is no batch minimum. Explicit email and web labels are included. Plain `no` stays a binary negative and requires a class before it can train this multiclass detector. A singleton lock prevents overlapping training. New replies received during training supersede that candidate before deployment.

Training uses two CPU threads, preserved reviewed baseline examples, immutable snapshots, and recording-group splits. Existing calibration/test assignments remain frozen; identical pixels cannot cross splits. Classes lacking independent recording coverage wait for more data. Candidate and incumbent run through native Vision/Core ML on the same held-out images. Deployment requires no per-class recall loss or false-positive increase, valid export parity, and enabled anomaly detection. The station then checks prediction parity and inference latency. Activation preserves the recognition checkpoint; failed health checks or an interrupted activation restore the previous model. Capture continues independently.

Private configuration requires `root`, `training_python`, `host` (SSH alias), `remote_app`, `remote_python`, and `remote_lab`. Seed `root/baseline/dataset-001` with the reviewed baseline snapshot. The training interpreter needs PyTorch, torchvision, scikit-learn, coremltools, NumPy and Pillow; Swift/Core ML compilation requires macOS. Install the controller with launchd `StartInterval=60`, `RunAtLoad=true`, and `ProcessType=Standard`. SSH must work noninteractively for that user.

`root/status.json` reports accepted label counts, phase, candidate/baseline versions, rejection reasons, and the last completed review fingerprint. Each immutable run retains its dataset, training log, evaluation, and runtime probe. A rejected candidate leaves the live detector unchanged and another changed review snapshot triggers the next attempt. This mechanism does not change email delivery limits or suppress valid alerts.

Successful automatic deployments enqueue one model-release email through the existing Apple Mail sender, from its configured sender to its configured recipient. The notice includes release time, model versions, and reviewed-label counts. It is queued only after live health verification; failed, superseded, and rolled-back candidates do not send release notices. Queueing retries after connection failures, and durable Mail receipts prevent blind duplicate submission. Release notices are checked between anomaly alerts so an outgoing batch cannot starve them.

Class corrections use native Vision/Core ML feature extraction during training, matching the live detector's crop resizing. Each correction preserves incumbent outputs unless its class decision passes the strictest calibration threshold supported by at least two independent recording groups, without additional incorrect overrides. Already-correct calibration examples remain valid evidence for later updates, so solving the fixed calibration set does not prevent learning from new labels. Cloud, bird, and other supported classes use the same correction mechanism. The existing held-out nonregression gate still applies. Exported decision scores are not calibrated probabilities. If no correction qualifies, the run waits for changed review data rather than repeatedly fitting the same snapshot. Baseline weights are retained alongside deployed packages so future corrections can preserve previously released behavior.

Training recipe hashes participate in run/model identity and completed-run bookkeeping: changing the trainer re-evaluates existing reviews, while a failed attempt cannot accidentally mark the new recipe complete. Evaluations include separately identified training-fit diagnostics for submitted corrections; these are not held-out generalization measurements. Service transitions now send TERM through the supervisor to flush the existing worker before its replacement starts.

A successful release also retires unsent alerts created by older models before that release. The Mail worker records cancellation receipts under its sender lock, preserves all clips, labels, and training data, and rechecks the release marker immediately before submission. New-model alerts and alerts from later candidates are retained. Failed or rolled-back candidates never trigger this cleanup; messages already submitted to Mail are not recalled. Cleanup is resumable and audited per release, without introducing email quotas.

### Provisional hourly training

An explicitly configured `provisional` period in the training controller config runs one cleanup-and-training cycle per elapsed hour for 30 days. The existing 60-second scheduler checks whether an hour is due; it does not retrain every minute. The same start/end timestamps and SSD identity are installed in the station's `auto-training/provisional-config.json`. Outside that period the normal review-triggered scheduler resumes automatically.

Each cycle records metrics before cleanup, retires unsent candidate email queue entries, advances the raw recognition checkpoint to current footage, and removes eligible unreviewed provisional video media. Labeled videos, email-reviewed context, completed reviews, confirmed anomalies, manual recordings, sent/in-flight/uncertain Mail submissions, saved alert evidence, and training data are preserved. Active or unfinished clips are deferred to a later cycle. Raw source segments are reclaimed by the existing spool retention after acknowledgment; skipped frames are explicitly audited as unanalyzed. Cleanup runs before training and therefore still happens if validation rejects a candidate. No new email quota is applied between cycles.

Training uses an immutable hourly snapshot even when labels have not changed. Unchanged labels and recipe do not cause replacement of an already validated model solely because another hour elapsed. All existing calibration, held-out regression, native prediction parity, and live health checks remain required for deployment. Failed training is recorded and retried the next hour; incomplete maintenance retries within its hour. Service restart receipts survive an interrupted cleanup.

The **Hourly training** navigation link (`/training`, JSON at `/api/training-history`) displays hourly metrics and validation outcomes. Candidate counts and queue cleanup are not accuracy measurements; held-out class metrics include their denominators. Hour zero records the preceding hour as the starting baseline. Reports and maintenance receipts remain available after the period expires.

Satellite labels are available in video review and email replies (`satellite` or `satellites`). For trajectory training, label the same object track in at least three distinct frames in Review detections. Linked observations preserve timestamps and motion features; a single email crop supplies an appearance label, not an inferred trajectory. Temporal suggestions remain subject to their existing validation requirements.

### Human-confirmed Internet Archive publication

Only completed web UI reviews containing an `anomalous` object authorize publication. Email replies remain training labels; model predictions and manual capture alone never authorize uploads. Finish the web review with **Done**. Multiple targets or completed reviews of the same session share one deterministic Archive item.

The lab's independent archive export worker reconciles reviews every 30 seconds. It aligns reviewed frames to the original session using encoded-picture hashes and produces `video.mp4` (unchanged camera pictures) and `video-annotated.mp4` (human boxes on explicitly reviewed frames). All reviewed boxes and labels are included in `review-annotations.json`. The annotated export must preserve frame count, dimensions and timing. Both videos must be uploaded, match their recorded checksums, and be downloadable before verification succeeds. Review edits invalidate eligibility until a current export is ready; updates replace files in the same item.

Export progress and blocked-session reasons are recorded in `uap-lab/archive-review-status.json` on the data volume. Missing full-session media blocks publication; saved review clips are not silently substituted for a full session. Sessions marked `archive_withdrawn` are never republished automatically. Existing training data and local review evidence are retained; the deployed publisher has local cleanup disabled.

The macOS web entry point runs independently of the lab worker. `scripts/install_web_frontend.py --app /path/to/ufo-field` installs `com.ufo-files.field.web` on port 8091 and moves the lab to loopback port 8092, preserving the public URL and a backup of the environment configuration. Hourly cleanup publishes a process-bound maintenance marker before stopping the lab. The front end serves a cleanup/reconnection page during downtime and preserves API upload and video range forwarding when the lab is available. Existing pages retain their document and unsaved controls, refresh their authorization after recovery, and resume without a forced reload; new visits automatically return to their original URL. Training that runs without interrupting the lab does not block the UI.

`/label-videos` shows saved, unreviewed detection crops in a gapless waterfall, loading at most 100 records per page with a stable ID cursor and a bounded scan of retired backlog entries. Category buttons appear on hover, keyboard focus, or touch. Each click verifies the native crop checksum, saves an auditable human review, and removes that detection from the queue; Undo uses the existing review-removal path. Original-frame inspection and the scrubbable video reviewer remain available. Quick labels do not complete or publish an entire session; publication still requires the existing completed web review. Imported videos remain available through Manual video review. Labels include house, antenna, and vehicle in the web UI, email replies, and training snapshots.

Review detections contains only detected objects from source videos. Every card provides an object crop, **Inspect frame** with the detection box, and **Review video** positioned at the detection time. Whole-video first-frame cards are retired, including older `source=videos` links and unsaved browser labels from those cards. Marking a detection **Anomalous** authorizes its source footage for the Archive pipeline; verified native frames identify the containing recording, and only explicitly reviewed frames receive boxes in the annotated export. Training uses reviewed object crops and manually drawn boxes, not labels generated from whole-video cards.

Capacity retention keeps reviewed negative crops and annotation metadata locally without pinning their full recordings. Eligible originals are removed locally only after a checksum-verified copy reaches the archive SSD. Manual recordings, anomalous or uncertain reviews, active analysis, and open review leases remain protected. Spool cleanup skips protected intervals and revisits them later, rather than blocking all later eligible segments.

### Recording-balanced learning and evaluation

Automatic training gives each class equal total weight and each recording group equal weight within its class. Exact duplicate crops share their group’s weight; every reviewed crop remains in the dataset. Binary candidates retain the incumbent’s accepted decisions and abstentions, then append corrections supported by at least five independent calibration examples across three recording groups with no false overrides. All existing native export, held-out per-class nonregression, station latency, and rollback checks still apply. New helper code and weighting settings are included in the training recipe identity.

`uap-lab/auto_training/compare_recording_models.py` compares immutable current and recording-balanced runs, incumbent-preserving decision replay, and recording-disjoint sigmoid calibration. Replay results are explicitly not production-qualified; the native exported model must be evaluated separately. Thresholds and corrections are selected on calibration recordings only. The repeatedly used historical test set is a regression benchmark; improvements on it do not establish prospective field accuracy.

The Metrics page separates correct/all examples, raw predictions before confidence filtering, classified coverage, and accuracy when classified. The latest result shows correct, incorrect, and unknown counts together.

### Automatic native model publication

After deployment and live-health verification, the training controller queues the exact model version for GitHub publication. The independent publication worker retries uploads without interrupting training or camera capture. Configure `model_publication.enabled` and `model_publication.repository` in the trainer configuration, and run `auto_training/model_publication.py --config <config>` on a recurring schedule. Queue, artifacts, status, and receipts live under the trainer’s SSD root in `model-publication/`.

Each `model-<version>` GitHub Release contains `model.tar.gz`, a model card, and SHA-256 checksums. The archive includes the Core ML package, restorable weights, inference policy, evaluation summary, and internal checksums. It excludes training images and individual review records. Releases remain drafts until every uploaded asset has been downloaded and its SHA-256 verified. Existing assets are never overwritten on retry. A publication failure retains a durable retry job; it does not retract the working deployed model.

Archive bundles include every explicitly reviewed frame under `frames/reviewed-<revision>/`, with full-resolution original and annotated PNG pairs. Originals are lossless decoded source frames, without cropping or resizing. `frames/reviewed-index.json` records frame numbers, source timestamps, all boxes, review IDs, dimensions, and SHA-256 checksums. Preview JPEG samples are not part of new Archive upload plans. Upload and local cleanup wait for the reviewed pairs to be ready and verified.

### Storage pressure recovery

The camera keeps a live preview when recording reaches its reserve. It stops writing video segments, reports `recording_paused` separately from camera errors, and disables recording controls. Recording resumes automatically after free space reaches the reserve plus 10% (at least 10 GiB). With a 100 GiB reserve, recovery resumes at 110 GiB. Switching modes briefly reopens the camera.

Run `capacity_receiver.py` with `cycle_seconds: 3600` and a LaunchAgent `StartInterval` of 60 seconds. It offloads continuously toward the configured target, records transfer progress, and retries failures on later cycles. Source eviction still requires a durable checksum-verified archive receipt. At the configured offload threshold, transient spool retention becomes ten minutes; analysis acknowledgments and evidence protections still apply.

Internet Archive cleanup defaults to no extra retention delay. Existing installations must set `cleanup_enabled: true` and `retention_seconds: 0` in private Internet Archive settings. Cleanup requires matching remote checksums and downloadable bundle assets, including the original video and reviewed frame pairs. Training crops and metadata remain local. Upload errors retain local evidence for retry. Sustained recording requires archival and cleanup throughput to keep pace with incoming data; preview-only mode protects visibility when recording cannot safely continue.

### Manual and hourly model releases

A successful manual Train request produces a distinct model version, evaluates it, activates it, and queues automatic GitHub publication. Manual training uses the newly trained classifier directly and does not require improvement over the incumbent or an unchanged-data check. Validation regressions remain visible in metrics and exported model cards. Training errors, changed review labels, export parity failures, station runtime failures, and failed activation health checks still prevent or roll back activation. Hourly training retains its existing correction selection, nonregression, and improvement gates.

### Model benchmark

New model comparisons use a uniformly random sample of 500 images from the current training split (all available images if fewer than 500 exist). Both models are scored on exactly the same sample. The seed, image identities, labels, and pixel hashes are saved in `training-benchmark.json`; retries reuse that sample. A new run draws a new sample. Calibration remains separate. This is a training-fit check, not held-out or prospective accuracy. Historical 386-image results remain labeled as historical held-out checks, and chart lines do not connect different image cohorts. Manual releases and hourly promotion rules otherwise keep their existing behavior.

Binary model output uses the anomaly threshold only: eligible detections at or above that threshold are Anomalous; all other successfully processed detections are Not Anomalous. Below-minimum-size proposals retain their explicit size status and default to Not Anomalous without fabricated scores. Inference failures remain errors and retain source evidence for retry. Runtime and benchmark evaluation share this decision rule. Comparisons using the former abstention rule retain their original values and are kept in separate chart cohorts.

### Unified detection review

Review detections is the shared object library (legacy Labeled objects links redirect here). All detections, Anomalous, Not Anomalous, Needs review, and Human-reviewed are filters over the same objects. The effective label is the human correction when one exists, otherwise the saved model classification. Automatic labels never count as human confirmation or authorize training/Internet Archive publication. Both classes save grouped detection crops; non-anomalous groups are marked review-only before publication and cannot generate anomaly mail. All views share shift-click range selection, select-all-loaded, and durable bulk classification. Corrections preserve crop checksums and review history.

## HQ frame review

The [HQ review role](hq-review/README.md) provides a bounded external-drive frame cache and a durable offline review queue for teammates. Videos stay on the field station; reviewed decisions synchronize when it reconnects.

### Hybrid shadow experiment

The HQ worker in `hybrid-training/` keeps the human-curated model live. It admits native, unreviewed crops only when three image views agree at ≥99.5% confidence and the human and shadow teachers agree. Human labels override machine labels by object identity and pixel identity. Every hybrid training run uses the latest verified human training backup plus qualifying machine examples; machine influence ramps gradually and is capped at 25% of human/base weight per class.

The collector runs separately from capture. Its defaults are a 2,000-crop machine pool, batches of at most 200 objects, at least 200 qualifying examples before training, and at most one training run per day. Training shares the human trainer's resource lock. Hybrid models are published as verified GitHub prereleases, never as the latest/live release. Switching the live model is not automated.

HQ `/models` shows both lanes and backup health. Comparisons record predictions before later human review, require capture after both models were trained, and compare the same model-version pair. These are reviewed-object statistics, not unbiased all-frame accuracy or false alarms per observation hour. Human review can subsequently enter both models' training data.

### HQ training-data backup

`training-backup/` mirrors original reviewed crops, annotation JSON, and training metadata to HQ external storage. Video files are excluded. It verifies image integrity, crop checksums, and annotation references before advancing the `current` snapshot. Failed, empty, or unexpectedly shrunken backups leave the previous verified snapshot intact. Unchanged backups do not create duplicate snapshots; retention keeps four recent snapshots and daily snapshots for 90 days. The installed HQ job runs every 15 minutes after login and retries when the field station reconnects.

To restore training data, use a verified snapshot's `email-reviews/`, annotation image files under `videos/`, and metadata together. `backup-inventory.json` records SHA-256 checksums; `backup-receipt.json` records the verified counts. The separately retained immutable `reviews.json` export and its `images/` directory also reconstruct the normalized training dataset. Neither backup should be treated as a video archive.

### Three HQ training lanes and automatic comparison

HQ external storage preserves four distinct datasets and their model runs: the human-reviewed lane (`field/auto-training` plus the verified training backup), the hybrid lane (`field/hybrid-training`), the machine-only lane (`field/machine-training`), and Human-curated (experimental) (`field/human-experimental`). Each run retains its own images and labels. Machine corpus records retain teacher identity and original machine labels even after collection-cache eviction. Hybrid labels defer to human reviews; machine-only training never imports human labels or uses human calibration crops. Its first teacher is an existing human-curated model, so this is machine-only supervision, not zero human influence. Both experimental lanes remain shadow-only.

`hybrid-training/benchmark_worker.py` automatically evaluates every available model after a version changes. Every comparison draws a fresh random sample of 500 human-reviewed training images and uses that exact sample for all models. Sample identities, random seed, copied images, predictions, and scores are preserved on HQ. This is training-fit evaluation, not independent unseen-footage accuracy. No new reviews are required for a comparison. Metrics offers four line styles, a metric selector, and floating hover cards that do not change page layout.

### YouTube session archives

`capture-station/youtube_sessions.py` rotates broadcasts at midnight, 6 a.m., noon, and 6 p.m. in America/Los_Angeles, including daylight-saving changes. Sessions receive dated titles and permanent watch URLs, recorded in the external runtime's `sessions.json`. Completed videos are preserved. The encoder remains continuous; the scheduler completes the previous broadcast and starts the next on the existing feed. It retries failed transitions and does not end a live session until the upcoming session has an active encoder.

The installed scheduler uses the existing signed-in Safari YouTube Studio live dashboard through its own request manager. Keep that session signed in; a missing session is reported as retry pending rather than silently abandoning the rotation. Its launch agent runs after login and every 15 seconds. This integration depends on Studio's interface; the encoder itself remains independent of it.


Human-curated (stable) remains the live default. Human-curated (experimental) is a separate HQ-only experiment lane, initially a preserved copy of the stable model, with its own human-reviewed training snapshot. The baseline therefore has the same model hash and scores as stable; it is not a newly trained experiment. Future experimental model versions are registered through that lane’s `status.json` (`shadow_folder`, `shadow_version`, `shadow_seed_only: false`) and automatically join the shared 500-image evaluations. Experiments never update the stable model or activate themselves on the field station. Each experiment must retain its dataset, settings, source model, and resulting artifacts in its own run directory. Its registry entry is `human_experimental`; the evaluator uses `experimental_root`. All images and artifacts remain on HQ external storage.


Machine-only experimental training does not require separate recording groups for internal calibration/test splits. It uses all valid preserved machine-labeled examples of both classes, recording-balanced weights, and a fixed anomalous threshold of 0.8. It reports no machine-labeled holdout accuracy. Export parity is checked separately, then the model joins the same fresh random 500 human-reviewed evaluation used by every available model. Human reference labels never train or calibrate the machine-only model; live activation remains disabled.


Train now starts one durable four-model cascade. Stable trains and activates first; the remaining lanes train sequentially in the last shared leaderboard order, using the ranking measure selected in Metrics (false-positive rate by default). Ties keep experimental, hybrid, machine-only order; unranked lanes run last. The order and machine-label manifests are frozen at cycle start. Human experimental and hybrid use the completed stable run’s human snapshot; machine-only retains machine supervision. Each lane receives a new immutable run ID per click. Experimental collectors continue gathering data but do not start independent scheduled training. The cycle publishes its models, then draws one fresh shared 500-image evaluation. Per-step completion and errors survive restarts; failed steps do not prevent the other lanes from running. Stable activation retries finish before followers start. Only stable can become live.


## Current licensing

Original UFO Files software is available under the **UFO Files Noncommercial Shared-Source License 1.0**: no commercial use; distributed derivatives and modified network services must provide corresponding source under the same terms. Original content is **CC BY-NC-SA 4.0**, only to the extent we control its rights.

See [LICENSE](LICENSE), [LICENSE-CONTENT.txt](LICENSE-CONTENT.txt), and [LICENSING.md](LICENSING.md) for scope, exceptions, and the transition from prior grants. These are source-available terms, not an OSI-approved open-source license. Third-party materials and public-domain records retain their own status.
