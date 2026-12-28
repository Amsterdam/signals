# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from import_export import fields, resources  # type: ignore[import-untyped]

from signals.apps.signals.models import DeletedSignal


class DeletedSignalResource(resources.ModelResource):
    signal_state = fields.Field(attribute='get_signal_state_display', column_name='signal_state')
    action = fields.Field(attribute='get_action_display', column_name='action')
    sub_category = fields.Field(attribute='category__name', column_name='sub_category')

    def dehydrate_signal_id(self, deleted_signal: DeletedSignal) -> str:
        # Excel can round large numeric identifiers.
        return str(deleted_signal.signal_id)

    class Meta:
        model = DeletedSignal
        fields = (
            'signal_id',
            'signal_state',
            'signal_state_set_at',
            'action',
            'deleted_at',
            'batch_uuid',
            'sub_category',
        )
        export_order = fields
