import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("businesses", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GeoPrompt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("question_text", models.TextField()),
                ("category", models.CharField(choices=[("location", "Location-Based"), ("service", "Service-Based"), ("commercial", "Commercial Intent"), ("informational", "Informational"), ("custom", "Custom")], default="service", max_length=32)),
                ("source", models.CharField(choices=[("template", "Template Generated"), ("ai_assisted", "AI Assisted"), ("manual", "Manual Custom")], default="template", max_length=32)),
                ("is_active", models.BooleanField(default=True)),
                ("display_order", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="geo_prompts", to="businesses.business")),
            ],
            options={"db_table": "prompts_geo_prompt", "ordering": ["display_order", "id"]},
        ),
        migrations.CreateModel(
            name="PromptSetVersion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version_number", models.PositiveIntegerField()),
                ("label", models.CharField(blank=True, max_length=120)),
                ("notes", models.TextField(blank=True)),
                ("is_approved", models.BooleanField(default=False)),
                ("is_current", models.BooleanField(default=False)),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("prompts_snapshot", models.JSONField(default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("approved_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="approved_prompt_sets", to=settings.AUTH_USER_MODEL)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="prompt_set_versions", to="businesses.business")),
            ],
            options={"db_table": "prompts_set_version", "ordering": ["-version_number"]},
        ),
        migrations.AddIndex(model_name="geoprompt", index=models.Index(fields=["business", "is_active"], name="prompts_geo_busines_12a4f1_idx")),
        migrations.AddIndex(model_name="geoprompt", index=models.Index(fields=["business", "category"], name="prompts_geo_busines_99c3b8_idx")),
        migrations.AddConstraint(model_name="promptsetversion", constraint=models.UniqueConstraint(fields=("business", "version_number"), name="uniq_business_prompt_version")),
        migrations.AddIndex(model_name="promptsetversion", index=models.Index(fields=["business", "is_current"], name="prompts_set_busines_41d2e5_idx")),
    ]
