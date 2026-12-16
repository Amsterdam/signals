# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
from unittest.mock import patch

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from signals.apps.search.documents.base import DocumentBase
from signals.apps.search.documents.signal import SignalDocument
from signals.apps.signals.factories import SignalFactory
from signals.apps.signals.models import Signal


class TestSignalDocumentPrepareBatch(TestCase):
    """
    prepare_batch() drives the Elasticsearch indexing path over the queryset from
    get_queryset(), which uses prefetch_related(). Django requires an explicit
    chunk_size for QuerySet.iterator() on such a queryset; omitting it raises
    ValueError as of Django 5.0.

    This path has no other test coverage (signals/apps/search/* is excluded from
    the coverage report), so it is asserted explicitly here.
    """

    def test_prepare_batch_yields_a_document_per_signal(self) -> None:
        signals = SignalFactory.create_batch(3)

        documents = list(SignalDocument.prepare_batch(SignalDocument().get_queryset()))

        self.assertEqual(len(documents), 3)
        self.assertEqual(
            {document['_id'] for document in documents},
            {signal.id for signal in signals},
        )

    def test_bulk_uses_stable_bounded_batches(self):
        signals = SignalFactory.create_batch(5)
        queryset = SignalDocument().get_queryset()
        indexed = []

        def index_batch(objects, size, using):
            indexed.append([obj.pk for obj in objects])
            if len(indexed) == 1:
                # Move an unread row ahead of the old updated_at ordering and add a new row.
                Signal.objects.filter(pk=signals[-1].pk).update(updated_at=timezone.now())
                SignalFactory()

        with patch.object(SignalDocument, 'bulk_batch', side_effect=index_batch):
            with patch.dict(connection.settings_dict, DISABLE_SERVER_SIDE_CURSORS=True):
                with CaptureQueriesContext(connection) as queries:
                    SignalDocument.bulk(queryset, 2)

        self.assertEqual(indexed, [[s.pk for s in signals[:2]], [s.pk for s in signals[2:4]], [signals[4].pk]])
        self.assertIsNone(queryset._result_cache)
        self.assertFalse(any('OFFSET' in query['sql'] for query in queries))

    def test_explicit_bounds_and_deleted_high_water(self):
        signals = SignalFactory.create_batch(4)
        high_water = signals[-1].pk
        signals[-1].delete()

        batches = list(SignalDocument.iter_batches(
            SignalDocument().get_queryset(), 1, after=signals[0].pk, high_water=high_water
        ))

        self.assertEqual([[obj.pk for obj in batch] for batch in batches], [[signals[1].pk], [signals[2].pk]])


class TestIndexDocumentsQueryset(SimpleTestCase):
    def test_supplied_queryset_is_not_evaluated_before_bulk(self):
        queryset = SignalDocument().get_queryset()
        with patch.object(SignalDocument, 'init'), patch.object(SignalDocument, 'bulk') as bulk:
            SignalDocument.index_documents(queryset=queryset)

        self.assertIsNone(queryset._result_cache)
        self.assertIsNone(bulk.call_args.args[0]._result_cache)

    def test_empty_queryset_does_not_fall_back_to_all_signals(self):
        queryset = SignalDocument().get_queryset().none()
        with patch.object(SignalDocument, 'get_queryset') as fallback:
            with patch.object(SignalDocument, 'init'), patch.object(SignalDocument, 'bulk') as bulk:
                SignalDocument.index_documents(queryset=queryset)

        fallback.assert_not_called()
        self.assertTrue(bulk.call_args.args[0].query.is_empty())

    def test_invalid_batch_size(self):
        with self.assertRaisesMessage(ValueError, 'Batch size must be positive'):
            list(DocumentBase.iter_batches(SignalDocument().get_queryset(), 0))
