# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2018 - 2023 Gemeente Amsterdam
from django.urls import path

from signals.apps.health.views import health, live, ready, started

urlpatterns = [
    path('health', health, name='health_check'),
    path('ready', ready, name='readiness_check'),
    path('started', started, name='startup_check'),
    path('live', live, name='liveness_check'),
]
