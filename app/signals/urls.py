# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2018 - 2023 Gemeente Amsterdam
from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from markdownx.views import MarkdownifyView

from signals.apps.api.generics.routers import BaseSignalsAPIRootView

# Remove "view website" button in the Django admin
admin.site.site_url = None

urlpatterns = [
    # Used to determine API health when deploying
    path('status/', include('signals.apps.health.urls')),

    # The Signals application is routed behind the HAproxy with `/signals/` as path.
    path('signals/', BaseSignalsAPIRootView.as_view()),
    path('signals/', include('signals.apps.api.urls')),

    # The Django admin
    path('signals/admin/', admin.site.urls),
    path('signals/markdownx/markdownify/', admin.site.admin_view(MarkdownifyView.as_view()),
         name='markdownx_markdownify'),

    # SOAP stand-in endpoints
    path('signals/sigmax/', include('signals.apps.sigmax.urls')),
]

if settings.DEBUG:
    from django.conf.urls.static import static

    media_root = static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += media_root

if settings.OIDC_RP_CLIENT_ID:
    urlpatterns += [
        path('signals/oidc/login_failure/', TemplateView.as_view(template_name='admin/oidc/login_failure.html')),
        path('signals/oidc/', include('mozilla_django_oidc.urls')),
    ]

if settings.SILK_ENABLED:
    urlpatterns += [path('silk/', include('silk.urls', namespace='silk'))]

# DRF Spectacular
urlpatterns += [
    path('signals/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('signals/swagger/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
]
