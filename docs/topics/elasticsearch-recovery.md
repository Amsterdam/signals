# Recovering the Elasticsearch index

`elastic_index --index-all --checkpoint ...` adds or replaces documents in the **existing** configured
`SEARCH.CONNECTION.INDEX`. It never clears or recreates the index. It uses the
same Signal primary keys as document IDs, so replaying a partially successful
batch is idempotent. The command requires a concrete index, not an alias.
This is an optional resumable mode of the existing command: without
`--checkpoint`, its existing options keep working. Checkpoint mode requires
`--index-all` and refuses clear/init, single-ID and date-range options.

Run it as a separate management-command process with the application's database
and Elasticsearch configuration. Use a dedicated process/container with its own
resource limits rather than occupying a Celery/THOR worker slot for hours.
Leave normal real-time indexing enabled. This command does not enqueue tasks,
disable schedules, or change cluster settings.

## Start, stop and resume

Provision a persistent, writable directory before starting. The example
`/persistent/index-recovery` **must be a mounted persistent volume or persistent
host directory**, not a container's writable layer, `/tmp`, or an ephemeral pod
volume. Mount it at the same path after replacing the process/container. The
filesystem must support POSIX `flock`, atomic replacement and `fsync`.

```shell
python manage.py elastic_index --index-all \
  --checkpoint /persistent/index-recovery/signals.json \
  --batch-size 500 --max-retries 3
```

The first invocation saves a start timestamp and the highest current Signal PK
before indexing. It reads at most 500 Signals per batch in ascending PK order,
including their prefetched relations. It does not evaluate the whole queryset,
use OFFSET pagination, or hold a database cursor across batches. Related data
and large individual documents still affect memory use; lower the batch size
for a **new** recovery if needed.

The checkpoint advances only after the entire Elasticsearch bulk batch succeeds.
Ctrl-C, process termination, database errors, and permanent indexing errors stop
the pass. Restart with the exact same command and checkpoint; the interrupted
batch may be replayed. A completed checkpoint makes subsequent recovery
invocations no-ops apart from target checks and checkpoint persistence. The
original high-water PK is retained, including across multi-day restarts: new
inserts do not extend the run.

Connection errors/timeouts, HTTP 429/500/502/503/504 and bulk item failures with
only those statuses receive at most `--max-retries` additional attempts per
batch, with exponential delays capped at 30 seconds. A bulk result containing
any permanent error stops immediately. Fix the reported problem before
resuming; do not skip the failed batch. Database/serialization/checkpoint errors
are not automatically retried.

Keep the checkpoint and its `.lock` sidecar together; never delete or edit them
while a process is running. Concurrent processes using the **same checkpoint**
are refused. This is a filesystem lock, not a cluster-wide indexing lock:
operators must use one shared checkpoint path for a recovery and must not run
other rebuilds or another recovery checkpoint against that index concurrently.
Normal single-document indexing may continue.

Resuming against a different database configuration, Elasticsearch cluster,
index name/UUID, or batch size is refused. Retry limits may change. The
checkpoint is written by atomic replacement and flushed to disk. Preserve it
outside the application's checkout. After an index recreation or database
restore/reset, start a new recovery with a **new** checkpoint; configuration
identity cannot detect restoring different data into the same database.

## Catch-up and verification

This is **not a point-in-time snapshot**. A recovery can race with normal
indexing and overwrite a newer document with an older version; deletes can
also race and leave stale documents. Related-model changes are not necessarily
reflected in `Signal.updated_at`. The command does not remove extra documents.

After the historical pass, run an explicit catch-up covering the saved
`started_at` date through the current date (not just the default last two days):

```shell
python manage.py elastic_index --from-date YYYY-MM-DD --to-date YYYY-MM-DD
python manage.py elastic_index --index-all \
  --checkpoint /persistent/index-recovery/signals.json \
  --batch-size 500 --verify-only
```

Dates use the application's timezone; include an earlier day if necessary to
cover the checkpoint timestamp. Repeat catch-up for changes during catch-up,
allow normal indexing to drain, and investigate missed related-model updates or
deletions separately. For a strict consistency audit, arrange a controlled
writer pause and reconciliation; neither this pass nor equal counts proves
content freshness or deletion consistency.

`--verify-only` performs bounded, read-only Elasticsearch `mget` requests for
every **currently existing database ID up to the original high-water**. It starts
at PK zero regardless of recovery progress and does not change the checkpoint
or index. It prints missing IDs and exits non-zero if any are absent or a
request/item fails. Counts alone are insufficient, especially because nested
Elasticsearch documents affect some counts. New IDs above the high-water,
extra/stale documents and field contents are outside this check.

If IDs are missing behind the completed checkpoint, investigate their failures
and start another non-destructive pass with a **new** checkpoint path; rerunning
the completed checkpoint intentionally does not rewind. A new full pass also
captures a new high-water and can cover missed related-model updates. Keep the
old checkpoint for audit. No live recovery is implied by these instructions.
