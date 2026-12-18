# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2023 Gemeente Amsterdam
import logging

from django.db import Error, connections
from django.http import HttpResponse

logger = logging.getLogger(__name__)


def health(request):
    try:
        connections['default'].cursor()
        return HttpResponse('Connectivity OK', content_type='text/plain', status=200)
    except Error as e:
        logging.error(e)
        return HttpResponse('Database connectivity failed', content_type='text/plain', status=500)


def ready(request):
    """Readiness probe endpoint.
    Checks for a DB connection."""
    return health(request)


def started(request):
    """Startup probe endpoint"""
    return HttpResponse('Startup OK', content_type='text/plain', status=200)


def live(request):
    """Liveness probe endpoint."""
    return HttpResponse('Liveness OK', content_type='text/plain', status=200)
