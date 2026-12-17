# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Gemeente Amsterdam, Vereniging van Nederlandse Gemeenten

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('signals', '0204_alter_category_departments_alter_category_questions'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='signal',
            index=models.Index(fields=['updated_at'], name='signals_sig_updated_bf3c4d_idx'),
        ),
    ]
