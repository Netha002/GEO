import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import apps.reports.models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("businesses", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MonthlyReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("report_year", models.PositiveSmallIntegerField()),
                ("report_month", models.PositiveSmallIntegerField()),
                ("period_start", models.DateField()),
                ("period_end", models.DateField()),
                ("status", models.CharField(choices=[("pending", "Pending"), ("generated", "Generated"), ("failed", "Failed")], default="pending", max_length=20)),
                ("methodology_version", models.CharField(default="1.0.0", max_length=32)),
                ("summary_data", models.JSONField(blank=True, default=dict)),
                ("pdf_file", models.FileField(blank=True, null=True, upload_to=apps.reports.models.report_upload_path)),
                ("generated_at", models.DateTimeField(blank=True, null=True)),
                ("error_message", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="monthly_reports", to="businesses.business")),
                ("generated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="generated_reports", to=settings.AUTH_USER_MODEL)),
            ],
            options={"db_table": "reports_monthly_report", "ordering": ["-report_year", "-report_month", "-generated_at"]},
        ),
        migrations.AddConstraint(
            model_name="monthlyreport",
            constraint=models.UniqueConstraint(fields=("business", "report_year", "report_month"), name="uniq_business_monthly_report"),
        ),
        migrations.AddIndex(
            model_name="monthlyreport",
            index=models.Index(fields=["business", "-report_year", "-report_month"], name="reports_mon_busines_ym_idx"),
        ),
    ]
