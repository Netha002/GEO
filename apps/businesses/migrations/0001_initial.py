import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import apps.businesses.validators


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Business",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=255)),
                ("website_url", models.URLField(max_length=500, validators=[apps.businesses.validators.validate_public_http_url])),
                ("normalized_domain", models.CharField(db_index=True, editable=False, max_length=255)),
                ("category", models.CharField(max_length=150)),
                ("description", models.TextField(blank=True)),
                ("country", models.CharField(default="India", max_length=100)),
                ("state", models.CharField(blank=True, max_length=100)),
                ("city", models.CharField(max_length=100)),
                ("contact_email", models.EmailField(max_length=254)),
                ("is_active", models.BooleanField(default=True)),
                ("is_demo_data", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="businesses", to=settings.AUTH_USER_MODEL)),
            ],
            options={"db_table": "businesses_business", "ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="BrandAlias",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("alias_name", models.CharField(max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="aliases", to="businesses.business")),
            ],
            options={"db_table": "businesses_brand_alias", "ordering": ["alias_name"]},
        ),
        migrations.CreateModel(
            name="BusinessService",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=200)),
                ("description", models.CharField(blank=True, max_length=400)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="services", to="businesses.business")),
            ],
            options={"db_table": "businesses_service", "ordering": ["name"]},
        ),
        migrations.CreateModel(
            name="Competitor",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=255)),
                ("website_url", models.URLField(blank=True, max_length=500, validators=[apps.businesses.validators.validate_public_http_url])),
                ("normalized_domain", models.CharField(blank=True, db_index=True, editable=False, max_length=255)),
                ("category", models.CharField(blank=True, max_length=150)),
                ("location", models.CharField(blank=True, max_length=200)),
                ("alternative_names", models.JSONField(blank=True, default=list)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="competitors", to="businesses.business")),
            ],
            options={"db_table": "businesses_competitor", "ordering": ["name"]},
        ),
        migrations.AddConstraint(model_name="business", constraint=models.UniqueConstraint(fields=("owner", "name"), name="uniq_business_owner_name")),
        migrations.AddIndex(model_name="business", index=models.Index(fields=["owner", "is_active"], name="businesses__owner_i_06e2e4_idx")),
        migrations.AddIndex(model_name="business", index=models.Index(fields=["normalized_domain"], name="businesses__normali_1e4a8c_idx")),
        migrations.AddConstraint(model_name="brandalias", constraint=models.UniqueConstraint(fields=("business", "alias_name"), name="uniq_business_alias")),
        migrations.AddConstraint(model_name="businessservice", constraint=models.UniqueConstraint(fields=("business", "name"), name="uniq_business_service_name")),
        migrations.AddConstraint(model_name="competitor", constraint=models.UniqueConstraint(fields=("business", "name"), name="uniq_business_competitor_name")),
        migrations.AddIndex(model_name="competitor", index=models.Index(fields=["business", "is_active"], name="businesses__busines_a91b22_idx")),
    ]
