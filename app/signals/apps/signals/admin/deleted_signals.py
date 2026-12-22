# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2022 Gemeente Amsterdam
from django.contrib import admin
from django.http import HttpRequest
from import_export.admin import ExportMixin  # type: ignore[import-untyped]
from import_export.formats.base_formats import XLSX  # type: ignore[import-untyped]

from signals.apps.signals.resources import DeletedSignalResource


class DeletedSignalAdmin(ExportMixin, admin.ModelAdmin):
    resource_classes = [DeletedSignalResource]

    fieldsets = (
        ('Signal information', {
            'fields': ('signal_id', 'signal_uuid', 'signal_created_at', 'signal_state', 'signal_state_set_at',
                       'get_category_name',)
        }),
        ('Action information', {
            'fields': ('note', 'action', 'deleted_at', 'get_deleted_by', 'batch_uuid',)
        }),
    )

    date_hierarchy = 'deleted_at'
    list_display = ('signal_id', 'signal_state', 'signal_state_set_at', 'action', 'deleted_at', 'batch_uuid',)
    list_select_related = True
    list_filter = ('action', 'deleted_at', )
    ordering = ('-deleted_at',)

    search_fields = ['signal_id__exact', ]

    def get_export_formats(self):
        return [XLSX]

    def has_export_permission(self, request: HttpRequest) -> bool:
        return self.has_view_permission(request) and super().has_export_permission(request)

    @admin.display(description='category')
    def get_category_name(self, obj):
        return obj.category.name

    @admin.display(description='deleted by')
    def get_deleted_by(self, obj):
        return obj.deleted_by or 'Signalen system'

    # No adding, editing or deleting allowed in the admin
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
