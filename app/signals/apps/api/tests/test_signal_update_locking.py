# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from unittest import mock, skipUnless

from django.db import OperationalError, connection, transaction
from rest_framework.test import APIClient, APITransactionTestCase

from signals.apps.signals import workflow
from signals.apps.signals.factories import SignalFactory
from signals.apps.signals.models import Priority, Signal, Status
from signals.apps.users.factories import SuperUserFactory


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class TestSignalUpdateLocking(APITransactionTestCase):
    def setUp(self):
        self.signal = SignalFactory(
            status__state=workflow.GEMELD,
            reporter__email='reporter@example.com',
        )
        self.user = SuperUserFactory()
        self.client.force_authenticate(self.user)
        self.url = f'/signals/v1/private/signals/{self.signal.pk}'
        self.payload = {
            'status': {'state': workflow.BEHANDELING, 'text': 'Updated'},
            'notes': [{'text': 'New note'}],
        }
        patcher = mock.patch('signals.apps.signals.managers.send_signals')
        self.send_signals = patcher.start()
        self.addCleanup(patcher.stop)

    def _patch_on_independent_connection(self, outer_atomic=False):
        client = APIClient()
        client.force_authenticate(self.user)
        try:
            with connection.cursor() as cursor:
                cursor.execute('SET lock_timeout = %s', ['7s'])
            if outer_atomic:
                with transaction.atomic():
                    started = monotonic()
                    response = client.patch(self.url, self.payload, format='json')
                    elapsed = monotonic() - started
                    self.assertEqual(self._lock_timeout(), '7s')
                    self.assertFalse(connection.needs_rollback)
            else:
                started = monotonic()
                response = client.patch(self.url, self.payload, format='json')
                elapsed = monotonic() - started
            self.assertEqual(self._lock_timeout(), '7s')
            return response, elapsed
        finally:
            connection.close()

    def _lock_timeout(self):
        with connection.cursor() as cursor:
            cursor.execute('SHOW lock_timeout')
            return cursor.fetchone()[0]

    def _wait_until_request_is_blocked(self):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute(
                    'SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted '
                    'AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))'
                )
                if cursor.fetchone()[0]:
                    return
            sleep(0.01)
        self.fail('The independent request did not wait for the signal row lock')

    def _assert_no_updates(self):
        self.signal.refresh_from_db()
        self.assertEqual(self.signal.status_id, self.original_status_id)
        self.assertEqual(self.signal.statuses.count(), self.original_status_count)
        self.assertEqual(self.signal.notes.count(), 0)
        self.send_signals.assert_not_called()

    def _remember_status(self):
        self.original_status_id = self.signal.status_id
        self.original_status_count = self.signal.statuses.count()

    def test_waits_then_updates_without_overwriting_committed_changes(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                locked = Signal.objects.select_for_update().get(pk=self.signal.pk)
                pending = executor.submit(self._patch_on_independent_connection)
                self._wait_until_request_is_blocked()
                self.assertFalse(pending.done())
                locked.priority = Priority.objects.create(
                    _signal=locked, priority=Priority.PRIORITY_HIGH,
                )
                locked.save()
                self.send_signals.assert_not_called()
            response, _ = pending.result(timeout=10)

        self.assertEqual(response.status_code, 200, response.data)
        self.signal.refresh_from_db()
        self.assertEqual(self.signal.status.state, workflow.BEHANDELING)
        self.assertEqual(self.signal.priority.priority, Priority.PRIORITY_HIGH)
        self.assertEqual(self.signal.notes.count(), 1)
        self.send_signals.assert_called_once()

    def test_timeout_returns_409_without_updates_or_events(self):
        self._remember_status()
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Signal.objects.select_for_update().get(pk=self.signal.pk)
                pending = executor.submit(self._patch_on_independent_connection)
                self._wait_until_request_is_blocked()
                response, elapsed = pending.result(timeout=10)

        self.assertEqual(response.status_code, 409, response.data)
        self.assertIn('Refresh', response.data['detail'])
        self.assertIn('retry', response.data['detail'])
        self.assertGreaterEqual(elapsed, 1.8)
        self.assertLess(elapsed, 5)
        self._assert_no_updates()

    def test_timeout_rolls_back_savepoints_and_restores_outer_timeout(self):
        self._remember_status()
        for atomic_requests in [False, True]:
            with self.subTest(atomic_requests=atomic_requests):
                with mock.patch.dict(connection.settings_dict, {'ATOMIC_REQUESTS': atomic_requests}):
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        with transaction.atomic():
                            Signal.objects.select_for_update().get(pk=self.signal.pk)
                            pending = executor.submit(self._patch_on_independent_connection, outer_atomic=True)
                            self._wait_until_request_is_blocked()
                            response, _ = pending.result(timeout=10)

                self.assertEqual(response.status_code, 409, response.data)
                self._assert_no_updates()

    def test_restores_timeout_before_updates_and_retains_outer_atomicity(self):
        previous_timeout = self._lock_timeout()
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('lock_timeout', '7s', true)")
            with Signal.actions.lock_for_update(self.signal):
                self.assertEqual(self._lock_timeout(), '7s')
                Signal.actions.update_multiple(self.payload, self.signal)
            self.assertEqual(self._lock_timeout(), '7s')
            self.send_signals.assert_not_called()
            transaction.set_rollback(True)

        self.assertEqual(self._lock_timeout(), previous_timeout)
        self.signal.refresh_from_db()
        self.assertEqual(self.signal.status.state, workflow.GEMELD)
        self.assertEqual(self.signal.notes.count(), 0)
        self.send_signals.assert_not_called()

    def test_revalidates_status_transition_after_waiting(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                locked = Signal.objects.select_for_update().get(pk=self.signal.pk)
                pending = executor.submit(self._patch_on_independent_connection)
                self._wait_until_request_is_blocked()
                locked.status = Status.objects.create(
                    _signal=locked, state=workflow.AFGEHANDELD, text='Already handled',
                )
                locked.save()
            response, _ = pending.result(timeout=10)

        self.assertEqual(response.status_code, 400, response.data)
        self.signal.refresh_from_db()
        self.assertEqual(self.signal.status.state, workflow.AFGEHANDELD)
        self.assertEqual(self.signal.statuses.count(), 2)
        self.assertEqual(self.signal.notes.count(), 0)
        self.send_signals.assert_not_called()

    def test_revalidates_reporter_email_after_waiting(self):
        self._remember_status()
        self.payload['status'] = {'state': workflow.REACTIE_GEVRAAGD, 'text': 'Please reply'}
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                locked = Signal.objects.select_for_update().get(pk=self.signal.pk)
                pending = executor.submit(self._patch_on_independent_connection)
                self._wait_until_request_is_blocked()
                locked.reporter.email = None
                locked.reporter.save()
            response, _ = pending.result(timeout=10)

        self.assertEqual(response.status_code, 400, response.data)
        self._assert_no_updates()

    def test_unrelated_database_errors_propagate(self):
        self._remember_status()
        for sql_fragment, sqlstate in [
            ('FOR UPDATE', '57014'),
            ('INSERT INTO "signals_status"', '55P03'),
        ]:
            with self.subTest(sql_fragment=sql_fragment, sqlstate=sqlstate):
                def fail_query(execute, sql, params, many, context):
                    if sql_fragment in sql:
                        return execute(f"DO $$ BEGIN RAISE SQLSTATE '{sqlstate}'; END $$", None, False, context)
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(fail_query):
                    with self.assertRaises(OperationalError) as raised:
                        self.client.patch(self.url, self.payload, format='json')
                self.assertEqual(raised.exception.__cause__.pgcode, sqlstate)
                self._assert_no_updates()

    def test_direct_manager_call_retains_nowait_behavior(self):
        self._remember_status()

        def update_directly():
            try:
                signal = Signal.objects.get(pk=self.signal.pk)
                started = monotonic()
                with self.assertRaises(OperationalError) as raised:
                    Signal.actions.update_multiple(self.payload, signal)
                self.assertEqual(raised.exception.__cause__.pgcode, '55P03')
                return monotonic() - started
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Signal.objects.select_for_update().get(pk=self.signal.pk)
                elapsed = executor.submit(update_directly).result(timeout=5)

        self.assertLess(elapsed, 1)
        self._assert_no_updates()
