# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2022 Gemeente Amsterdam
from django.db import connection
from django.test import override_settings
from django.urls import include, path
from django.utils import timezone
from faker import Faker
from freezegun import freeze_time
from rest_framework.status import HTTP_200_OK, HTTP_401_UNAUTHORIZED
from rest_framework.test import APITestCase

from signals.apps.api.views import NamespaceView
from signals.apps.my_signals.models import Token
from signals.apps.signals.factories import SignalFactory

urlpatterns = [
    path('v1/relations/', NamespaceView.as_view(), name='signal-namespace'),
    path('', include('signals.apps.my_signals.urls')),
]


class NameSpace:
    urlpatterns: list


test_urlconf = NameSpace()
test_urlconf.urlpatterns = urlpatterns


fake = Faker()


@override_settings(ROOT_URLCONF=test_urlconf)
class TestMySignalsLoggedInReporterEndpoint(APITestCase):
    endpoint = '/my/signals/me'

    def test_me_endpoint(self):
        for _ in range(5):
            email = fake.free_email()
            SignalFactory.create(reporter__email=email)

            token = Token.objects.create(reporter_email=email)
            request_headers = {'HTTP_AUTHORIZATION': f'Token {token.key}'}

            response = self.client.get(self.endpoint, **request_headers)

            self.assertEqual(response.status_code, HTTP_200_OK)
            self.assertEqual(response.json()['email'], email)

    def test_me_endpoint_expired_token(self):
        email = fake.free_email()

        now = timezone.now()
        with freeze_time(now - timezone.timedelta(days=7)):
            token = Token.objects.create(reporter_email=email)

        request_headers = {'HTTP_AUTHORIZATION': f'Token {token.key}'}

        response = self.client.get(self.endpoint, **request_headers)
        self.assertEqual(response.status_code, HTTP_401_UNAUTHORIZED)
        self.assertEqual(response.json()['detail'], 'Invalid token.')

    def test_me_endpoint_rejects_dotless_i_token_for_ascii_reporter(self):
        if connection.vendor != 'postgresql':
            self.skipTest('The reported email comparison issue depends on PostgreSQL collation behavior')

        reporter_email = 'reporter@gmail.com'
        lookalike_email = 'reporter@gma\u0131l.com'
        with connection.cursor() as cursor:
            cursor.execute('SELECT UPPER(%s) = UPPER(%s)', [lookalike_email, reporter_email])
            if not cursor.fetchone()[0]:
                self.skipTest('The configured PostgreSQL collation does not reproduce the reported UPPER() collision')

        SignalFactory.create(reporter__email=reporter_email)
        token = Token.objects.create(reporter_email=lookalike_email)
        request_headers = {'HTTP_AUTHORIZATION': f'Token {token.key}'}

        response = self.client.get(self.endpoint, **request_headers)
        self.assertEqual(response.status_code, HTTP_401_UNAUTHORIZED)
