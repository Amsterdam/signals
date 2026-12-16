# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2019 - 2021 Gemeente Amsterdam
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from timeit import default_timer as timer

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
    _dry_run = False

    def add_arguments(self, parser):
        parser.add_argument('-c', '--clear-index', action='store_true', dest='_clear_index', help='Clear the index')
        parser.add_argument('-d', '--delete', action='store_true', dest='_clear_index', help='Delete the index, deprecated use --clear-index instead')  # noqa
        parser.add_argument('--dry-run', action='store_true', dest='_dry_run', help='Dry-run mode')
        parser.add_argument('--index-all', action='store_true', dest='_index_documents', help='Index all Signals')
        parser.add_argument('--init', action='store_true', dest='_init_index', help='Init the index')
        parser.add_argument('--signal-id', type=str, dest='signal_id', help='A specific signal that need re-indexing')
        parser.add_argument('--signal-ids', type=str, dest='signal_ids', help='A set of signals that need re-indexing')
        parser.add_argument('--from-date', type=str, dest='from_date', help='Index all signals from date, format YYYY-MM-DD')  # noqa
        parser.add_argument('--to-date', type=str, dest='to_date', help='Index all signals from date, format YYYY-MM-DD')  # noqa
        parser.add_argument('--checkpoint', type=Path, help='Resume --index-all using this persistent absolute path')
        parser.add_argument('--batch-size', type=int, help='Checkpoint batch size (default: 500)')
        parser.add_argument('--max-retries', type=int, help='Transient ES retries per checkpoint batch (default: 3)')
        parser.add_argument('--verify-only', action='store_true',
                            help='With --index-all --checkpoint, check missing IDs without indexing')

    def handle(self, *args, **options):
        start = timer()
        self.stdout.write('Elastic management command')

        if options['checkpoint'] is not None:
            self._recover_index(options)
        elif options['batch_size'] is not None or options['max_retries'] is not None or options['verify_only']:
            raise CommandError('--batch-size, --max-retries and --verify-only require --index-all --checkpoint')
        else:
            ping = True if self._dry_run else SignalDocument.ping()
            if not ping:
                self.stderr.write('* Elastic cluster is unreachable!')
            else:
                self._apply_options(**options)

        stop = timer()
        self.stdout.write(f'Time: {stop - start:.2f} second(s)')
        self.stdout.write('Done!')

    def _apply_options(self, **options):
        self._dry_run = options['_dry_run']
        if self._dry_run:
            self.stdout.write('* Dry Run enabled, no changes will be made to the index')

        if options['_clear_index']:
            self._clear_index()

        if options['_init_index'] and not options['_clear_index']:
            self._init_index()

        if options['signal_id']:
            self._index_signal(signal_id=int(options['signal_id']))
        elif options['signal_ids']:
            self._index_signals(signal_ids=list(map(int, options['signal_ids'].split(','))))
        elif options['from_date'] or options['to_date']:
            from_date = options['from_date'] or None
            to_date = options['to_date'] or None
            self._index_date_range(from_date, to_date)
        elif options['_index_documents']:
            self._index_documents()
        else:
            self.stdout.write('* No index option given')

    def _clear_index(self):
        self.stdout.write('* Clear the index')
        if not self._dry_run:
            SignalDocument.clear_index()
            self._init_index()

    def _init_index(self):
        self.stdout.write('* Init the index')
        if not self._dry_run:
            SignalDocument.init()

    def _index_documents(self):
        self.stdout.write('* Index all Signals in bulk')
        if not self._dry_run:
            SignalDocument.index_documents()

    def _index_signal(self, signal_id):
        self.stdout.write(f'* Index Signal #{signal_id}')

        try:
            signal = Signal.objects.get(pk=signal_id)
        except Signal.DoesNotExist:
            self.stderr.write(f'* Signal #{signal_id} does not exists')
            return None

        if not self._dry_run:
            SignalDocument.init()
            signal_document = SignalDocument.create_document(signal)
            signal_document.save()

    def _index_signals(self, signal_ids):
        self.stdout.write(f'* Indexing Signals: #{", #".join(map(str, signal_ids))}')

        signal_qs = Signal.objects.filter(id__in=signal_ids).order_by('-updated_at')
        signal_qs_ids = signal_qs.values_list('id', flat=True)
        ids_diff = set(signal_ids) - set(signal_qs_ids)
        if ids_diff:
            self.stderr.write(f'* Signals not found #{", #".join(map(str, ids_diff))}')
        else:
            if not self._dry_run:
                SignalDocument.index_documents(queryset=signal_qs)

    def _recover_index(self, options):
        if not options['_index_documents'] or any(options[key] for key in (
            '_clear_index', '_init_index', 'signal_id', 'signal_ids', 'from_date', 'to_date'
        )):
            raise CommandError('--checkpoint requires --index-all and cannot be combined with other index operations')
        path = options['checkpoint']
        size = options['batch_size'] if options['batch_size'] is not None else 500
        retries = options['max_retries'] if options['max_retries'] is not None else 3
        if not path.is_absolute() or not path.parent.is_dir():
            raise CommandError('Checkpoint requires an absolute path in an existing persistent directory')
        if size < 1 or retries < 0:
            raise CommandError('Batch size must be positive and max retries non-negative')
        if options['_dry_run']:
            self.stdout.write('* Dry Run enabled, no index or checkpoint changes will be made')
            return
        try:
            # Keep the lock inode: unlinking it allows two processes to lock different files.
            with path.with_name(path.name + '.lock').open('a') as lock:
                self._lock(lock)
                self._resume_index(path, size, retries, options['verify_only'])
        except (OSError, ValueError, TransportError, BulkIndexError) as exc:
            if isinstance(exc, BulkIndexError):
                failures = [item.get('index', {}) for item in exc.errors[:10]]
                self.stderr.write(f"Failed bulk IDs/statuses (first 10): "
                                  f"{[(item.get('_id'), item.get('status')) for item in failures]}")
            raise CommandError(f'Recovery stopped; rerun with the same checkpoint: {exc}') from exc

    def _lock(self, lock):
        if os.name != 'posix':
            raise CommandError('Checkpoint locking requires a POSIX filesystem')
        import fcntl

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

    def _resume_index(self, path, size, retries, verify_only):
        client = SignalDocument._get_connection()
        queryset = SignalDocument().get_queryset()
        target = retry(lambda: self._target(client, queryset), retries, self.stderr)
        if path.exists():
            state = read_checkpoint(path, target, size)
        elif verify_only:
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
        if verify_only:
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

    def _index_date_range(self, from_date=None, to_date=None):
        if not from_date and not to_date:
            self.stderr.write('* At least a from date or a to date needs to be specified')
            return

        if from_date:
            from_date = timezone.make_aware(timezone.datetime.strptime(from_date, '%Y-%m-%d'))
        else:
            from_date = timezone.now()
        from_date = from_date.replace(hour=00, minute=00, second=00)  # Beginning of the given day

        if to_date:
            to_date = timezone.make_aware(timezone.datetime.strptime(to_date, '%Y-%m-%d'))
        else:
            to_date = timezone.now()
        to_date = to_date + timezone.timedelta(days=1)
        to_date = to_date.replace(hour=00, minute=00, second=00)  # Beginning of the next day

        if to_date < from_date:
            self.stderr.write('* To date cannot be before the from date')
            return

        signal_qs = Signal.objects.filter(updated_at__range=[from_date, to_date]).order_by('-updated_at')
        self.stdout.write(f'* Indexing Signals in range from {from_date:%Y-%m-%d %H:%M:%S} to '
                          f'{to_date:%Y-%m-%d %H:%M:%S}, found {signal_qs.count()} signals')
        if not self._dry_run:
            SignalDocument.index_documents(queryset=signal_qs)
