# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
import fcntl
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from django.core.management import BaseCommand, CommandError
from django.db import connections
from django.utils import timezone
from elasticsearch import ConnectionError, TransportError
from elasticsearch.helpers import BulkIndexError

from signals.apps.search.documents.signal import SignalDocument
from signals.apps.signals.models import Signal

TRANSIENT_STATUSES = {429, 500, 502, 503, 504}


def retry(operation, retries, stderr):
    for attempt in range(retries + 1):
        try:
            return operation()
        except (TransportError, BulkIndexError) as exc:
            if isinstance(exc, BulkIndexError):
                transient = bool(exc.errors) and all(
                    item.get('index', {}).get('status') in TRANSIENT_STATUSES for item in exc.errors
                )
            else:
                transient = isinstance(exc, ConnectionError) or exc.status_code in TRANSIENT_STATUSES
            if not transient or attempt == retries:
                raise
            delay = min(2 ** attempt, 30)
            stderr.write(f'Transient Elasticsearch error; retry {attempt + 1}/{retries} in {delay}s')
            time.sleep(delay)


def write_checkpoint(path, state):
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
            name = handle.name
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if name is not None and os.path.exists(name):
            os.unlink(name)


def read_checkpoint(path, target, batch_size):
    with path.open() as handle:
        state = json.load(handle)
    if not isinstance(state, dict) or set(state) != {
        'version', 'target', 'batch_size', 'started_at', 'high_water', 'last_pk'
    }:
        raise CommandError('Invalid checkpoint structure')
    if state['version'] != 1 or state['target'] != target or state['batch_size'] != batch_size:
        raise CommandError('Checkpoint target, version or batch size differs; refusing to resume')
    if not all(type(state[key]) is int for key in ('high_water', 'last_pk')):
        raise CommandError('Invalid checkpoint IDs')
    if not 0 <= state['last_pk'] <= state['high_water']:
        raise CommandError('Invalid checkpoint ID range')
    if not isinstance(state['started_at'], str) or timezone.datetime.fromisoformat(state['started_at']).tzinfo is None:
        raise CommandError('Invalid checkpoint start time')
    return state


class Command(BaseCommand):
    help = 'Recover an existing concrete Elasticsearch index without clearing it (POSIX filesystem required)'

    def add_arguments(self, parser):
        parser.add_argument('--checkpoint', required=True, type=Path, help='Absolute path on persistent storage')
        parser.add_argument('--batch-size', default=500, type=int)
        parser.add_argument('--max-retries', default=3, type=int, help='Retries per batch for transient ES errors')
        parser.add_argument('--verify-only', action='store_true',
                            help='Read-only missing-ID check up to the saved high-water')

    def handle(self, *args, **options):
        path = options['checkpoint']
        if not path.is_absolute() or not path.parent.is_dir():
            raise CommandError('Checkpoint requires an absolute path in an existing persistent directory')
        if options['batch_size'] < 1 or options['max_retries'] < 0:
            raise CommandError('Batch size must be positive and max retries non-negative')
        try:
            # Keep the lock inode: unlinking it allows two processes to lock different files.
            with path.with_name(path.name + '.lock').open('a') as lock:
                self._lock(lock)
                self._run(path, options)
        except (OSError, ValueError, TransportError, BulkIndexError) as exc:
            if isinstance(exc, BulkIndexError):
                failures = [item.get('index', {}) for item in exc.errors[:10]]
                self.stderr.write(f"Failed bulk IDs/statuses (first 10): "
                                  f"{[(item.get('_id'), item.get('status')) for item in failures]}")
            raise CommandError(f'Recovery stopped; rerun with the same checkpoint: {exc}') from exc

    def _lock(self, lock):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CommandError('Another process holds this checkpoint lock') from exc

    def _target(self, client, queryset):
        index = SignalDocument._default_index(None)
        indices = client.indices.get_settings(index=index)
        if set(indices) != {index}:
            raise CommandError('Recovery requires SEARCH.CONNECTION.INDEX to name one concrete index, not an alias')
        database = connections[queryset.db].settings_dict
        identity = {
            'database': {key: database.get(key) for key in ('ENGINE', 'HOST', 'PORT', 'NAME')},
            'cluster': client.info()['cluster_uuid'],
            'index': index,
            'index_uuid': indices[index]['settings']['index']['uuid'],
        }
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def _run(self, path, options):
        client = SignalDocument._get_connection()
        queryset = SignalDocument().get_queryset()
        size = options['batch_size']
        retries = options['max_retries']
        target = retry(lambda: self._target(client, queryset), retries, self.stderr)
        if path.exists():
            state = read_checkpoint(path, target, size)
        elif options['verify_only']:
            raise CommandError('Verification requires an existing checkpoint')
        else:
            state = {
                'version': 1,
                'target': target,
                'batch_size': size,
                'started_at': timezone.now().isoformat(),
                'high_water': queryset.order_by('-pk').values_list('pk', flat=True).first() or 0,
                'last_pk': 0,
            }
            write_checkpoint(path, state)
        self.stdout.write(
            f"Started {state['started_at']}; high-water {state['high_water']}; last PK {state['last_pk']}"
        )
        if options['verify_only']:
            self._verify(client, state, size, retries)
        else:
            self._recover(path, state, queryset, size, retries)

    def _recover(self, path, state, queryset, size, retries):
        for objects in SignalDocument.iter_batches(
            queryset, size, after=state['last_pk'], high_water=state['high_water']
        ):
            retry(lambda: SignalDocument.bulk_batch(objects, size), retries, self.stderr)
            state['last_pk'] = objects[-1].pk
            write_checkpoint(path, state)
            self.stdout.write(f"Indexed through PK {state['last_pk']} / {state['high_water']}")
        # The final IDs may have been deleted since the high-water was captured.
        state['last_pk'] = state['high_water']
        write_checkpoint(path, state)
        self.stdout.write('Recovery pass complete. Run catch-up and --verify-only; this is not a consistent snapshot.')

    def _verify(self, client, state, size, retries):
        after = 0
        missing = 0
        while after < state['high_water']:
            ids = list(Signal.objects.filter(pk__gt=after, pk__lte=state['high_water'])
                       .order_by('pk').values_list('pk', flat=True)[:size])
            if not ids:
                break
            result = retry(
                lambda: client.mget(index=SignalDocument._default_index(None), body={'ids': ids}, _source=False),
                retries, self.stderr,
            )
            if len(result['docs']) != len(ids) or any('error' in doc for doc in result['docs']):
                raise CommandError('Incomplete mget response or per-document error; verification failed')
            absent = [doc['_id'] for doc in result['docs'] if not doc['found']]
            if absent:
                self.stdout.write(f"Missing IDs: {', '.join(absent)}")
                missing += len(absent)
            after = ids[-1]
        if missing:
            raise CommandError(f'{missing} database IDs missing from the index up to PK {state["high_water"]}')
        self.stdout.write(f'No missing database IDs up to PK {state["high_water"]}. Content/deletions not verified.')
