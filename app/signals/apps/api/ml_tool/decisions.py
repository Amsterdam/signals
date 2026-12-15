# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
import logging

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from signals.apps.signals.models import Category

logger = logging.getLogger(__name__)

FALLBACK_CATEGORY = 'overig/overig'


def _parse_decision(response: requests.Response, categories: dict[str, Category]) -> tuple[str, float]:
    answer = response.json()['answers']['category']
    choice = answer['choice']
    # The form uses the probability of the selected pair for both category levels.
    score = answer['probabilities'][choice]
    if (
        answer['type'] != 'choice'
        or choice not in categories
        or type(score) not in (int, float)
        or not 0 <= score <= 1
    ):
        raise ValueError('Invalid category decision')
    return choice, score


def predict(text: str) -> tuple[Category, float]:
    if not isinstance(text, str) or not text.strip() or len(text) > 3000:
        raise ValidationError('A description of 1 to 3000 characters is required.')

    active_categories = Category.objects.select_related('parent').filter(
        is_active=True, parent__is_active=True
    )
    categories = {f'{category.parent.slug}/{category.slug}': category for category in active_categories}
    if FALLBACK_CATEGORY not in categories:
        raise ImproperlyConfigured('Decisions requires an active Overig / Overig category')

    question = {
        'type': 'choice',
        'instructions': f'Choose the best matching subcategory. If none matches, select {FALLBACK_CATEGORY}.',
        'criteria': {
            key: f'{category.parent.name} > {category.name}. {category.description or ""}'.strip()
            for key, category in categories.items()
        },
    }

    payload = {'state': text, 'questions': {'category': question}}
    if settings.LLM_MODEL:
        payload['model'] = settings.LLM_MODEL

    try:
        response = requests.post(
            settings.LLM_API_URL,
            headers={'Authorization': f'Bearer {settings.LLM_API_KEY}'},
            json=payload,
            timeout=(0.5, 2.5),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise requests.HTTPError(response=response)

        choice, score = _parse_decision(response, categories)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        reason = type(exc).__name__
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            reason = f'HTTP {exc.response.status_code}'
        logger.warning('Category decision failed (%s)', reason)
        choice, score = FALLBACK_CATEGORY, 0.0

    return categories[choice], score
