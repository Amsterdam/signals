# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam
from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.management import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Send a test email using the configured email backend.'

    def add_arguments(self, parser):
        parser.add_argument('-r', '--recipient', help='Email address to send the test email to.')

    def handle(self, *args, **options):
        connection = get_connection(backend=settings.CELERY_EMAIL_BACKEND)
        message = EmailMessage(
            subject='Test email',
            body='This is a test email to verify the email connection.',
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[options['recipient']],
            connection=connection,
        )

        if message.send() != 1:
            raise CommandError('The test email was not sent.')

        self.stdout.write(self.style.SUCCESS(f"Test email sent to {options['recipient']}."))
