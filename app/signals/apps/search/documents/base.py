# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2019 - 2021 Gemeente Amsterdam
import logging

from django.db.models import Case, QuerySet, When
from elasticsearch.helpers import bulk
from elasticsearch_dsl import Document, Index, Search

log = logging.getLogger(__name__)


class CustomSearch(Search):

    def __init__(self, **kwargs):
        self._queryset = kwargs.pop('queryset', None)
        super().__init__(**kwargs)

    def _clone(self):
        s = super()._clone()
        s._queryset = self._queryset
        return s

    def to_queryset(self, response=None, keep_order=True, user=None):
        response = response if response else self._response

        pks = [result.id for result in response.hits]
        qs = self._queryset.filter(pk__in=pks)

        if keep_order:
            preserved_order = Case(*[When(pk=pk, then=pos) for pos, pk in enumerate(pks)])
            qs = qs.order_by(preserved_order)

        return qs.filter_for_user(user=user) if user else qs


class DocumentBase(Document):
    def get_queryset(self):
        return self.get_model().objects.all()

    @classmethod
    def search(cls, using=None, index=None):
        return CustomSearch(
            using=cls._get_using(using),
            index=cls._default_index(index),
            doc_type=[cls],
            queryset=cls().get_queryset(),
        )

    @classmethod
    def clear_index(cls, index=None):
        index_instance = Index(cls._default_index(index))
        if index_instance.exists():
            index_instance.delete()

    @classmethod
    def prepare_batch(cls, queryset, chunk_size=2000):
        objects = queryset.iterator(chunk_size=chunk_size) if isinstance(queryset, QuerySet) else queryset
        for obj in objects:
            yield cls().create_document(obj).create_document_dict()

    @classmethod
    def iter_batches(cls, queryset, size, after=0, high_water=None):
        if size < 1:
            raise ValueError('Batch size must be positive')
        if high_water is None:
            high_water = queryset.order_by('-pk').values_list('pk', flat=True).first() or 0
        while after < high_water:
            objects = list(queryset.filter(pk__gt=after, pk__lte=high_water).order_by('pk')[:size])
            if not objects:
                break
            yield objects
            after = objects[-1].pk

    @classmethod
    def bulk_batch(cls, objects, size, using=None):
        bulk(
            client=cls._get_connection(using),
            actions=cls.prepare_batch(objects, chunk_size=size),
            chunk_size=size,
        )

    @classmethod
    def bulk(cls, queryset, size, using=None):
        for objects in cls.iter_batches(queryset, size):
            cls.bulk_batch(objects, size, using)

    @classmethod
    def index_documents(cls, index=None, using=None, batch=1000, queryset=None):
        qs = queryset.all() if queryset is not None else cls().get_queryset()

        cls.init(index, using)
        cls.bulk(qs, batch, using)

    @classmethod
    def ping(cls, using=None):
        es = cls._get_connection(using)
        return es.ping()
