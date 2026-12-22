from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0002_email_delivery_fields"),
    ]

    operations = [
        migrations.AlterField(
            model_name="monthlyreport",
            name="email_status",
            field=models.CharField(
                choices=[
                    ("not_sent", "Not Sent"),
                    ("sending", "Sending"),
                    ("sent", "Sent"),
                    ("failed", "Failed"),
                    ("skipped", "Skipped"),
                ],
                db_index=True,
                default="not_sent",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="monthlyreport",
            name="email_claimed_at",
            field=models.DateTimeField(
                blank=True,
                help_text="Timestamp when a worker claimed this report email outside the DB transaction.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="monthlyreport",
            name="email_attempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
