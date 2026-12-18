# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
from io import StringIO

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings


class TestEmailConnection(SimpleTestCase):
    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.dummy.EmailBackend',
        CELERY_EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    def test_sends_test_email_to_recipient_using_delivery_backend(self):
        output = StringIO()

        call_command('test_email_connection', recipient='recipient@example.com', stdout=output)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, 'Test email')
        self.assertEqual(mail.outbox[0].body, 'This is a test email to verify the email connection.')
        self.assertEqual(mail.outbox[0].from_email, settings.DEFAULT_FROM_EMAIL)
        self.assertEqual(mail.outbox[0].to, ['recipient@example.com'])
        self.assertIn('Test email sent to recipient@example.com.', output.getvalue())
