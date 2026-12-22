from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0002_remediation_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="providerexecution",
            name="updated_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddIndex(
            model_name="providerexecution",
            index=models.Index(
                fields=["status", "updated_at"],
                name="monitoring__status_upd_idx",
            ),
        ),
    ]
