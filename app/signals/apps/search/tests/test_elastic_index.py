# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
import fcntl
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from elasticsearch import ConnectionTimeout, TransportError
from elasticsearch.helpers import BulkIndexError

from signals.apps.search.management.commands import elastic_index as recovery


class TestRecoverIndex(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'checkpoint.json'
        self.output = StringIO()
        self.errors = StringIO()
        self.document = self.enterContext(patch.object(recovery, 'SignalDocument'))
        self.enterContext(patch.object(recovery.Command, '_target', return_value='target'))
        self.sleep = self.enterContext(patch.object(recovery.time, 'sleep'))
        self.high_water_query = self.document.return_value.get_queryset.return_value.order_by.return_value
        self.high_water_query.values_list.return_value.first.return_value = 10
        self.document.iter_batches.return_value = [[SimpleNamespace(pk=2)], [SimpleNamespace(pk=10)]]

    def run_command(self, **options):
        call_command('elastic_index', '--index-all', checkpoint=self.path, batch_size=2,
                     stdout=self.output, stderr=self.errors, **options)

    def state(self):
        return json.loads(self.path.read_text())

    def test_existing_index_all_without_checkpoint_is_unchanged(self):
        call_command('elastic_index', '--index-all', stdout=self.output)
        self.document.index_documents.assert_called_once_with()
        self.document.bulk_batch.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_checkpoint_dry_run_does_not_contact_services_or_create_files(self):
        self.run_command(_dry_run=True)
        self.document._get_connection.assert_not_called()
        self.document.bulk_batch.assert_not_called()
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_checkpoint_refuses_other_operations(self):
        for options in ({'_clear_index': True}, {'_init_index': True}, {'signal_id': '1'},
                        {'signal_ids': '1,2'}, {'from_date': '2026-01-01'}, {'to_date': '2026-01-02'}):
            with self.subTest(options=options):
                with self.assertRaisesMessage(CommandError, 'cannot be combined'):
                    self.run_command(**options)
        self.document.clear_index.assert_not_called()
        self.document._get_connection.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_recovery_options_require_checkpoint_and_index_all(self):
        with self.assertRaisesMessage(CommandError, 'require --index-all --checkpoint'):
            call_command('elastic_index', '--index-all', batch_size=500, stdout=self.output)
        with self.assertRaisesMessage(CommandError, '--checkpoint requires --index-all'):
            call_command('elastic_index', checkpoint=self.path, stdout=self.output)

    def test_partial_failure_replays_batch_and_retains_original_high_water(self):
        failure = BulkIndexError('partial failure', [{'index': {'status': 400}}])
        self.document.bulk_batch.side_effect = [None, failure]
        with self.assertRaises(CommandError):
            self.run_command()

        self.assertEqual(self.state()['last_pk'], 2)
        self.assertEqual(self.state()['high_water'], 10)
        self.sleep.assert_not_called()
        self.document.bulk_batch.side_effect = None
        self.document.iter_batches.return_value = [[SimpleNamespace(pk=10)]]
        self.high_water_query.values_list.return_value.first.return_value = 20
        self.run_command()

        self.assertEqual(self.document.iter_batches.call_args.kwargs, {'after': 2, 'high_water': 10})
        self.assertEqual(self.state()['last_pk'], 10)
        self.assertEqual(self.state()['high_water'], 10)
        self.document.init.assert_not_called()
        self.document.clear_index.assert_not_called()

    def test_transient_partial_failure_retries_entire_batch(self):
        objects = [SimpleNamespace(pk=10)]
        self.document.iter_batches.return_value = [objects]
        self.document.bulk_batch.side_effect = [
            BulkIndexError('busy', [{'index': {'status': 429}}]), None,
        ]
        self.run_command()

        self.assertEqual(self.document.bulk_batch.call_count, 2)
        for call in self.document.bulk_batch.call_args_list:
            self.assertEqual(call.args, (objects, 2))
        self.assertEqual(self.state()['last_pk'], 10)
        self.sleep.assert_called_once_with(1)

    def test_exhausted_connection_timeouts_do_not_advance_checkpoint(self):
        self.document.bulk_batch.side_effect = ConnectionTimeout('TIMEOUT', 'timed out', TimeoutError())
        with self.assertRaises(CommandError):
            self.run_command(max_retries=2)

        self.assertEqual(self.document.bulk_batch.call_count, 3)
        self.assertEqual(self.state()['last_pk'], 0)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [1, 2])

    def test_mixed_permanent_failure_is_not_retried(self):
        self.document.bulk_batch.side_effect = BulkIndexError('failed', [
            {'index': {'status': 429}}, {'index': {'status': 400}},
        ])
        with self.assertRaises(CommandError):
            self.run_command()
        self.sleep.assert_not_called()
        self.assertEqual(self.state()['last_pk'], 0)

    def test_changed_target_and_batch_size_are_rejected(self):
        self.run_command()
        original = self.path.read_text()
        with patch.object(recovery.Command, '_target', return_value='other'):
            with self.assertRaisesMessage(CommandError, 'differs'):
                self.run_command()
        with self.assertRaisesMessage(CommandError, 'differs'):
            call_command('elastic_index', '--index-all', checkpoint=self.path, batch_size=3)
        self.assertEqual(self.path.read_text(), original)

    def test_corrupt_checkpoint_is_not_replaced(self):
        self.path.write_text('{broken')
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertEqual(self.path.read_text(), '{broken')
        self.document.bulk_batch.assert_not_called()

    def test_existing_checkpoint_lock_blocks_second_process(self):
        with self.path.with_name(self.path.name + '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesMessage(CommandError, 'checkpoint lock'):
                self.run_command()
        self.assertFalse(self.path.exists())

    def test_interruption_after_indexing_replays_uncommitted_batch(self):
        self.document.bulk_batch.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_command()
        self.assertEqual(self.state()['last_pk'], 0)

    def test_failed_checkpoint_replace_preserves_previous_position(self):
        self.document.iter_batches.return_value = []
        self.run_command()
        original = self.path.read_text()
        with patch.object(recovery.os, 'replace', side_effect=OSError('disk error')):
            with self.assertRaises(CommandError):
                self.run_command()
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(
            sorted(p.name for p in self.path.parent.iterdir()), ['checkpoint.json', 'checkpoint.json.lock']
        )

    def test_verification_reports_missing_ids_without_writes(self):
        self.run_command()
        original = self.path.read_text()
        self.document.bulk_batch.reset_mock()
        signal = self.enterContext(patch.object(recovery, 'Signal'))
        signal.objects.filter.return_value.order_by.return_value.values_list.return_value.__getitem__.side_effect = [
            [1, 2], [],
        ]
        client = self.document._get_connection.return_value
        client.mget.return_value = {'docs': [{'_id': '1', 'found': True}, {'_id': '2', 'found': False}]}

        with self.assertRaisesMessage(CommandError, '1 database IDs missing'):
            self.run_command(verify_only=True)

        self.assertIn('Missing IDs: 2', self.output.getvalue())
        self.assertEqual(self.path.read_text(), original)
        self.document.bulk_batch.assert_not_called()

    def test_verification_fails_on_document_errors(self):
        self.run_command()
        signal = self.enterContext(patch.object(recovery, 'Signal'))
        signal.objects.filter.return_value.order_by.return_value.values_list.return_value.__getitem__.return_value = [1]
        self.document._get_connection.return_value.mget.return_value = {'docs': [{'error': 'unavailable'}]}
        with self.assertRaisesMessage(CommandError, 'verification failed'):
            self.run_command(verify_only=True)

    def test_target_identity_includes_database_cluster_and_index_uuid(self):
        client = Mock()
        client.indices.get_settings.return_value = {'signals': {'settings': {'index': {'uuid': 'index-1'}}}}
        client.info.return_value = {'cluster_uuid': 'cluster-1'}
        self.document._default_index.return_value = 'signals'
        queryset = SimpleNamespace(db='default')
        # Use the implementation, not the setUp replacement.
        with patch.object(recovery.Command, '_target', ORIGINAL_TARGET):
            command = recovery.Command()
            original = command._target(client, queryset)
            client.info.return_value = {'cluster_uuid': 'cluster-2'}
            self.assertNotEqual(command._target(client, queryset), original)
            client.info.return_value = {'cluster_uuid': 'cluster-1'}
            client.indices.get_settings.return_value['signals']['settings']['index']['uuid'] = 'index-2'
            self.assertNotEqual(command._target(client, queryset), original)
            client.indices.get_settings.return_value['signals']['settings']['index']['uuid'] = 'index-1'
            with patch.dict(recovery.connections['default'].settings_dict, NAME='other'):
                self.assertNotEqual(command._target(client, queryset), original)
            client.indices.get_settings.return_value = {'other': {}}
            with self.assertRaises(CommandError):
                command._target(client, queryset)

    def test_transport_status_classification(self):
        for status, expected_calls in [(503, 2), (403, 1)]:
            with self.subTest(status=status):
                operation = Mock(side_effect=TransportError(status, 'failed'))
                with self.assertRaises(TransportError):
                    recovery.retry(operation, 1, self.errors)
                self.assertEqual(operation.call_count, expected_calls)


ORIGINAL_TARGET = recovery.Command._target
