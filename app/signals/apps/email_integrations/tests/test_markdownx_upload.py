# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse


class TestMarkdownxUpload(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.staff = SimpleNamespace(is_active=True, is_staff=True)

    @patch('markdownx.forms.default_storage.save')
    def test_upload_endpoint_is_unavailable(self, save):
        image = SimpleUploadedFile('image.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                                   content_type='image/svg+xml')
        response = self.client.post('/signals/markdownx/upload/', {'image': image},
                                    HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 404)
        save.assert_not_called()

    def test_markdown_preview_requires_staff_and_still_works(self):
        url = reverse('markdownx_markdownify')
        token = 'a' * 32
        for user, expected in ((AnonymousUser(), 302), (SimpleNamespace(is_active=True, is_staff=False), 302),
                               (SimpleNamespace(is_active=False, is_staff=True), 302), (self.staff, 200)):
            with self.subTest(user=user):
                request = self.factory.post(url, {'content': '**preview**'}, HTTP_X_CSRFTOKEN=token)
                request.COOKIES[settings.CSRF_COOKIE_NAME] = token
                request.user = user
                response = resolve(url).func(request)
                self.assertEqual(response.status_code, expected)
                if expected == 200:
                    self.assertContains(response, '<strong>preview</strong>')
