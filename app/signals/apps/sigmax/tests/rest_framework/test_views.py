# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2018 - 2023 Gemeente Amsterdam, Vereniging van Nederlandse Gemeenten
"""
Test reception of StUF SOAP requests.
"""

from unittest import mock

from django.contrib.auth.models import Permission
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import override_settings
from lxml import etree
from rest_framework.status import HTTP_200_OK

from signals.apps.sigmax.stuf_protocol.incoming.actualiseerZaakstatus_Lk01 import (
    ACTUALISEER_ZAAK_STATUS
)
from signals.apps.signals import workflow
from signals.apps.signals.factories import SignalFactoryValidLocation
from signals.apps.signals.models import Signal
from signals.apps.users.factories import UserFactory
from signals.test.utils import SIAReadWriteUserMixin, SignalsBaseApiTestCase

SOAP_ENDPOINT = '/signals/sigmax/soap'


class TestSoapEndpoint(SIAReadWriteUserMixin, SignalsBaseApiTestCase):
    def setUp(self):
        sigmax_user = UserFactory.create(first_name='sigmax', last_name='sigmax')
        sigmax_permission = Permission.objects.get(codename="perform_sigmax_updates")
        sigmax_user.user_permissions.add(sigmax_permission)
        sigmax_user.save()

        self.sigmax_user = sigmax_user

    def test_routing(self):
        """Check that routing for Sigmax is active and correct"""
        response = self.client.get(SOAP_ENDPOINT)
        self.assertNotEqual(response.status_code, 404)

    @mock.patch('signals.apps.sigmax.rest_framework.views.handle_actualiseerZaakstatus_Lk01', autospec=True)
    def test_http_verbs(self, patched):
        """Check that the SOAP endpoint only accepts POST and OPTIONS"""
        # Test following methods are not allowed:
        not_allowed = ['GET', 'PUT', 'PATCH', 'DELETE', 'HEAD']
        self.client.force_authenticate(user=self.superuser)

        for verb in not_allowed:
            method = getattr(self.client, verb.lower())
            response = method(SOAP_ENDPOINT)
            self.assertEqual(
                response.status_code,
                405,
                f'{SOAP_ENDPOINT} must not accept HTTP method {verb}'
            )

        # Test allowed methods:
        response = self.client.options(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 200)  # OPTIONS is exempt from authorization checks

        patched.return_value = HttpResponse(status=HTTP_200_OK)
        self.client.force_authenticate(user=self.sigmax_user)
        response = self.client.post(SOAP_ENDPOINT, HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS)
        self.assertEqual(response.status_code, 200)

    @mock.patch('signals.apps.sigmax.rest_framework.views.handle_actualiseerZaakstatus_Lk01', autospec=True)
    def test_authentication_and_authorization(self, patched):
        # Not authenticated
        response = self.client.post(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 401)

        response = self.client.options(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 401)

        # Authenticated, not authorized
        self.client.force_authenticate(user=self.sia_read_write_user)
        response = self.client.post(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 403)

        response = self.client.options(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 200)

        # Authenticated and authorized
        patched.return_value = HttpResponse(status=HTTP_200_OK)
        self.client.force_authenticate(user=self.sigmax_user)
        response = self.client.post(SOAP_ENDPOINT, HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS)
        self.assertEqual(response.status_code, 200)

    def test_soap_action_missing(self):
        """SOAP endpoint must reject messages with missing SOAPaction header"""
        self.client.force_authenticate(user=self.sigmax_user)

        response = self.client.post(SOAP_ENDPOINT)
        self.assertEqual(response.status_code, 500)
        self.assertIn('Fo03', response.content.decode('utf-8', 'strict'))

    @mock.patch('signals.apps.sigmax.rest_framework.views.handle_actualiseerZaakstatus_Lk01', autospec=True)
    @mock.patch('signals.apps.sigmax.rest_framework.views.handle_unsupported_soap_action', autospec=True)
    def test_soap_action_routing(self, handle_unsupported, handle_known):
        """Check that correct function is called based on SOAPAction header"""
        handle_unsupported.return_value = HttpResponse('Required by view function')
        handle_known.return_value = HttpResponse('Required by view function')

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # check that actualiseerZaakstatus_lk01 is routed correctly
        self.client.post(SOAP_ENDPOINT, HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
                         content_type='text/xml')
        handle_known.assert_called_once()
        handle_unsupported.assert_not_called()
        handle_known.reset_mock()
        handle_unsupported.reset_mock()

        # check that something else is send to handle_unsupported_soap_action
        wrong_action = 'http://example.com/unsupported'
        self.client.post(SOAP_ENDPOINT, data='<a>DOES NOT MATTER</a>', HTTP_SOAPACTION=wrong_action,
                         content_type='text/xml')

        handle_known.assert_not_called()
        handle_unsupported.assert_called_once()

    def test_wrong_soapaction_results_in_fo03(self):
        """Check that we send a StUF Fo03 when we receive an unsupported SOAPAction"""
        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # Check that wrong action is replied to with XML, StUF Fo03, status 500, utf-8 encoding.
        wrong_action = 'http://example.com/unsupported'
        response = self.client.post(SOAP_ENDPOINT, data='<a>DOES NOT MATTER</a>',
                                    HTTP_SOAPACTION=wrong_action, content_type='text/xml')

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.charset, 'utf-8')
        xml_text = response.content.decode('utf-8')
        tree = etree.fromstring(xml_text)  # will fail if not XML

        namespaces = {'stuf': 'http://www.egem.nl/StUF/StUF0301'}
        found = tree.xpath('//stuf:stuurgegevens/stuf:berichtcode', namespaces=namespaces)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].text, 'Fo03')

    def test_no_signal_for_message(self):
        """Test that we generate a Fo03 if no signal can be found to go with it."""
        self.assertEqual(Signal.objects.count(), 0)

        mocked_signal = mock.Mock(sia_id='SIA-1234567890')
        # generate test message
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', {
            'signal': mocked_signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'HALLO',
        })

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        response = self.client.post(
            SOAP_ENDPOINT, data=incoming_msg, HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        # check that the request was rejected because no signal is present in database
        self.assertEqual(response.status_code, 500)
        self.assertIn('Melding met sia_id', response.content.decode('utf-8', 'strict'))

    def test_with_signal_for_message_wrong_state(self):
        signal = SignalFactoryValidLocation.create()
        self.assertEqual(Signal.objects.count(), 1)

        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'HALLO',
        })

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        response = self.client.post(
            SOAP_ENDPOINT, data=incoming_msg, HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        self.assertEqual(response.status_code, 500)
        self.assertIn(str(signal.sia_id), response.content.decode('utf-8', 'strict'))
        self.assertIn('Fo03', response.content.decode('utf-8', 'strict'))

    def test_with_signal_for_message_correct_state(self):
        signal = SignalFactoryValidLocation.create()
        signal.status.state = workflow.VERZONDEN
        signal.status.save()
        signal.refresh_from_db()

        self.assertEqual(Signal.objects.count(), 1)

        incoming_context = {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'Op locatie geweest, niets aangetroffen',
            'resultaat_toelichting': 'Het probleem is opgelost',
            'resultaat_datum': '2018101111485276',
        }
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', incoming_context)

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        response = self.client.post(
            SOAP_ENDPOINT,
            data=incoming_msg,
            HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(str(signal.sia_id), response.content.decode('utf-8', 'strict'))
        self.assertIn('Bv03', response.content.decode('utf-8', 'strict'))

        signal.refresh_from_db()
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(
            signal.status.text,
            'Op locatie geweest, niets aangetroffen: Het probleem is opgelost'
        )
        self.assertEqual(signal.status.extra_properties, {
            'sigmax_datum_afgehandeld': incoming_context['resultaat_datum'],
            'sigmax_resultaat': incoming_context['resultaat_omschrijving'],
            'sigmax_reden': incoming_context['resultaat_toelichting'],
        })
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)

    def test_with_signal_for_message_correct_state_new_style_zaak_identificatie(self):
        signal = SignalFactoryValidLocation.create()
        signal.status.state = workflow.VERZONDEN
        signal.status.save()
        signal.refresh_from_db()

        self.assertEqual(Signal.objects.count(), 1)

        incoming_context = {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'Op locatie geweest, niets aangetroffen',
            'resultaat_toelichting': 'Het probleem is opgelost',
            'resultaat_datum': '2018101111485276',
            'sequence_number': '05',
        }
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', incoming_context)

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        response = self.client.post(
            SOAP_ENDPOINT,
            data=incoming_msg,
            HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(str(signal.sia_id) + '.05', response.content.decode('utf-8', 'strict'))
        self.assertIn('Bv03', response.content.decode('utf-8', 'strict'))

        signal.refresh_from_db()
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(
            signal.status.text,
            'Op locatie geweest, niets aangetroffen: Het probleem is opgelost'
        )
        self.assertEqual(signal.status.extra_properties, {
            'sigmax_datum_afgehandeld': incoming_context['resultaat_datum'],
            'sigmax_resultaat': incoming_context['resultaat_omschrijving'],
            'sigmax_reden': incoming_context['resultaat_toelichting'],
        })
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)

    def test_with_signal_for_message_correct_state_no_resultaat_toelichting(self):
        signal = SignalFactoryValidLocation.create()
        signal.status.state = workflow.VERZONDEN
        signal.status.save()
        signal.refresh_from_db()

        self.assertEqual(Signal.objects.count(), 1)

        incoming_context = {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'Op locatie geweest, niets aangetroffen',
            'resultaat_toelichting': '',  # is translated to 'reden' upon reception
            'resultaat_datum': '2018101111485276',
        }
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', incoming_context)

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        response = self.client.post(
            SOAP_ENDPOINT,
            data=incoming_msg,
            HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(str(signal.sia_id), response.content.decode('utf-8', 'strict'))
        self.assertIn('Bv03', response.content.decode('utf-8', 'strict'))

        signal.refresh_from_db()
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(
            signal.status.text,
            'Op locatie geweest, niets aangetroffen: Geen reden aangeleverd vanuit THOR'
        )
        self.assertEqual(signal.status.extra_properties, {
            'sigmax_datum_afgehandeld': incoming_context['resultaat_datum'],
            'sigmax_resultaat': incoming_context['resultaat_omschrijving'],
            'sigmax_reden': incoming_context['resultaat_toelichting'],
        })
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD_EXTERN)

    @override_settings(
        SIGMAX_END_STATE_IS_AFGEHANDELD=True,
        SIGMAX_END_STATE_IS_AFGEHANDELD_STATUS_TEXT='Test opgelost bericht'
    )
    def test_with_sigmax_end_state_is_afgehandeld_enabled_and_afgerond_result(self):
        """Test that when SIGMAX_END_STATE_IS_AFGEHANDELD=True and resultaat='afgerond',
        the signal gets AFGEHANDELD status instead of AFGEHANDELD_EXTERN"""
        signal = SignalFactoryValidLocation.create()
        signal.status.state = workflow.VERZONDEN
        signal.status.save()
        signal.refresh_from_db()

        self.assertEqual(Signal.objects.count(), 1)

        incoming_context = {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'afgerond',  # This triggers the special behavior
            'resultaat_toelichting': 'Het probleem is opgelost',
            'resultaat_datum': '2018101111485276',
        }
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', incoming_context)

        # authenticate
        self.client.force_authenticate(user=self.sigmax_user)

        # call our SOAP endpoint
        with mock.patch('signals.apps.email_integrations.tasks.send_mail_reporter.delay') as send_mail_reporter, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                SOAP_ENDPOINT,
                data=incoming_msg,
                HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
                content_type='text/xml',
            )

        self.assertEqual(response.status_code, 200)
        # A single status update, so the reporter is mailed only once
        send_mail_reporter.assert_called_once_with(pk=signal.pk)

        signal.refresh_from_db()
        # Should be AFGEHANDELD instead of AFGEHANDELD_EXTERN when setting is enabled
        self.assertEqual(signal.status.state, workflow.AFGEHANDELD)
        # Should use the special status text
        self.assertEqual(signal.status.text, 'Test opgelost bericht')
        self.assertEqual([note.text for note in signal.notes.all()], ['afgerond: Het probleem is opgelost'])
        self.assertFalse(signal.statuses.filter(state=workflow.AFGEHANDELD_EXTERN).exists())

    @override_settings(SIGMAX_END_STATE_IS_AFGEHANDELD=True)
    def test_sigmax_end_state_does_not_close_signal_that_was_not_sent(self):
        signal = SignalFactoryValidLocation.create(status__state=workflow.BEHANDELING)

        incoming_context = {
            'signal': signal,
            'tijdstipbericht': '20180927100000',
            'resultaat_omschrijving': 'afgerond',
            'resultaat_toelichting': 'Het probleem is opgelost',
            'resultaat_datum': '2018101111485276',
        }
        incoming_msg = render_to_string('sigmax/actualiseerZaakstatus_Lk01.xml', incoming_context)

        self.client.force_authenticate(user=self.sigmax_user)
        response = self.client.post(
            SOAP_ENDPOINT,
            data=incoming_msg,
            HTTP_SOAPACTION=ACTUALISEER_ZAAK_STATUS,
            content_type='text/xml',
        )

        self.assertEqual(response.status_code, 500)
        signal.refresh_from_db()
        self.assertEqual(signal.status.state, workflow.BEHANDELING)
