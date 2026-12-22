from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="monthlyreport",
            name="email_status",
            field=models.CharField(
                choices=[
                    ("not_sent", "Not Sent"),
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
            name="email_recipient",
            field=models.EmailField(blank=True, max_length=254),
        ),
        migrations.AddField(
            model_name="monthlyreport",
            name="email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="monthlyreport",
            name="email_error",
            field=models.TextField(blank=True),
        ),
    ]
