# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from unittest.mock import patch

import requests
from django.test import override_settings
from rest_framework.response import Response

from signals.apps.classification.models import Classifier
from signals.apps.signals.factories import CategoryFactory
from signals.test.utils import SignalsBaseApiTestCase


@override_settings(LLM_API_URL='https://provider.example/decisions', LLM_MODEL=None)
class TestDecisionsPrediction(SignalsBaseApiTestCase):
    base = 'http://testserver/signals/v1/public/terms/categories'

    def setUp(self):
        CategoryFactory.create(parent__name='Street', name='lamp')
        self.post = self.enterContext(patch('signals.apps.api.ml_tool.decisions.requests.post'))
        self.post.return_value.status_code = 200
        self.post.return_value.json.return_value = {'answers': {'category': {
            'type': 'choice', 'choice': 'street/lamp', 'probabilities': {'street/lamp': 0.87}, 'confidence': 0.66,
        }}}

    def predict(self):
        response = self.client.post('/signals/category/prediction', {'text': 'Broken streetlight'}, format='json')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_active_choices_and_probability(self):
        CategoryFactory.create(parent__name='Street', name='inactive', is_active=False)
        url = f'{self.base}/street'
        self.assertEqual(self.predict(), {
            'hoofdrubriek': [[url], [0.87]],
            'subrubriek': [[f'{url}/sub_categories/lamp'], [0.87]],
        })
        payload = self.post.call_args.kwargs['json']
        self.assertNotIn('model', payload)
        choices = payload['questions']['category']['criteria']
        self.assertIn('street/lamp', choices)
        self.assertNotIn('street/inactive', choices)

    def test_invalid_answer_or_timeout_falls_back_to_overig(self):
        fallback = [[f'{self.base}/overig/sub_categories/overig'], [0.0]]
        self.post.return_value.json.return_value = {'answers': {'category': {
            'type': 'choice', 'choice': 'unknown/slug', 'probabilities': {'unknown/slug': 0.99},
        }}}
        self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.return_value.json.return_value = {}
        self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.side_effect = requests.Timeout()
        self.assertEqual(self.predict()['subrubriek'], fallback)

    def test_missing_text_skips_provider(self):
        for body in ({}, []):
            response = self.client.post('/signals/category/prediction', body, format='json')
            self.assertEqual(response.status_code, 400)
        self.post.assert_not_called()

    @override_settings(LLM_API_URL='')
    @patch('signals.apps.classification.views.MlPredictCategoryView.get_prediction_new_ml_proxy')
    def test_decisions_disabled_keeps_active_classifier(self, predict):
        Classifier.objects.create(name='Local', is_active=True)
        predict.return_value = Response({'source': 'classifier'})
        self.assertEqual(self.predict(), {'source': 'classifier'})
        self.post.assert_not_called()

    @override_settings(LLM_API_URL=None)
    @patch('signals.apps.classification.views.MlPredictCategoryView.get_prediction_old_ml_proxy')
    def test_decisions_disabled_keeps_legacy_proxy(self, predict):
        predict.return_value = Response({'source': 'legacy'})
        self.assertEqual(self.predict(), {'source': 'legacy'})
        self.post.assert_not_called()
