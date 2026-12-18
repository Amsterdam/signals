# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape
from freezegun import freeze_time
from openpyxl import load_workbook  # type: ignore[import-untyped]

from signals.apps.signals import workflow
from signals.apps.signals.admin.deleted_signals import DeletedSignalAdmin
from signals.apps.signals.factories import CategoryFactory
from signals.apps.signals.models import Category, DeletedSignal
from signals.apps.users.factories import UserFactory


@override_settings(TIME_ZONE='Europe/Amsterdam')
class DeletedSignalAdminExportTest(TestCase):
    category: Category
    viewer: User

    @classmethod
    def setUpTestData(cls) -> None:
        cls.category = CategoryFactory.create()
        cls.viewer = UserFactory.create(is_staff=True)
        cls.viewer.user_permissions.add(Permission.objects.get(
            content_type__app_label='signals',
            codename='view_deletedsignal',
        ))

    def create_deleted_signal(
        self, signal_id: int, deleted_at: datetime, action: str = 'automatic', batch_uuid: UUID | None = None,
    ) -> DeletedSignal:
        with freeze_time(deleted_at):
            return DeletedSignal.objects.create(
                signal_id=signal_id,
                signal_uuid=uuid4(),
                category=self.category,
                signal_state=workflow.AFGEHANDELD,
                signal_state_set_at=datetime(2024, 12, 1, 12, tzinfo=UTC),
                signal_created_at=datetime(2024, 11, 1, 12, tzinfo=UTC),
                action=action,
                batch_uuid=batch_uuid,
            )

    def test_export_uses_filters_and_includes_all_pages(self):
        self.client.force_login(self.viewer)
        batch_uuid = uuid4()
        self.create_deleted_signal(1, datetime(2024, 12, 31, 22, 45, tzinfo=UTC))
        large_signal_id = 1234567890123456789
        self.create_deleted_signal(large_signal_id, datetime(2024, 12, 31, 23, 15, tzinfo=UTC), batch_uuid=batch_uuid)
        self.create_deleted_signal(3, datetime(2025, 2, 1, 12, tzinfo=UTC))
        self.create_deleted_signal(4, datetime(2025, 2, 2, 12, tzinfo=UTC), action='manual')

        changelist_url = reverse('admin:signals_deletedsignal_changelist')
        export_url = reverse('admin:signals_deletedsignal_export')
        filters = {'action__exact': 'automatic', 'deleted_at__year': 2025}
        with patch.object(DeletedSignalAdmin, 'list_per_page', 1):
            changelist = self.client.get(changelist_url, filters)
            self.assertContains(changelist, f'href="{export_url}?{escape(urlencode(filters))}"')
            response = self.client.get(export_url, filters)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertTrue(response['Content-Disposition'].endswith('.xlsx"'))
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(list(workbook.active.values), [
            ('signal_id', 'signal_state', 'signal_state_set_at', 'action', 'deleted_at', 'batch_uuid', 'sub_category'),
            (
                '3', 'Afgehandeld', datetime(2024, 12, 1, 13), 'Automatic',
                datetime(2025, 2, 1, 13), None, self.category.name,
            ),
            (
                str(large_signal_id), 'Afgehandeld', datetime(2024, 12, 1, 13), 'Automatic',
                datetime(2025, 1, 1, 0, 15), str(batch_uuid), self.category.name,
            ),
        ])

    def test_export_respects_signal_id_search(self):
        self.client.force_login(self.viewer)
        self.create_deleted_signal(1, datetime(2025, 2, 1, 12, tzinfo=UTC))
        self.create_deleted_signal(2, datetime(2025, 2, 2, 12, tzinfo=UTC))

        response = self.client.get(reverse('admin:signals_deletedsignal_export'), {'q': '1'})

        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(list(workbook.active.values)[1:], [
            (
                '1', 'Afgehandeld', datetime(2024, 12, 1, 13), 'Automatic',
                datetime(2025, 2, 1, 13), None, self.category.name,
            ),
        ])

    def test_export_requires_permission_to_view_deleted_signals(self):
        self.client.force_login(UserFactory.create(is_staff=True))

        response = self.client.get(reverse('admin:signals_deletedsignal_export'))

        self.assertEqual(response.status_code, 403)
