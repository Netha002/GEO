from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0003_provider_execution_updated_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="providerexecution",
            name="lock_token",
            field=models.UUIDField(
                blank=True,
                db_index=True,
                help_text="Unique fencing token assigned when a worker claims this execution; prevents stale workers from writing results after reclaim.",
                null=True,
            ),
        ),
    ]
