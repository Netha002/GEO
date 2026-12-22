from django.db import migrations, models
from django.db.models import Q


def assign_initial_roles(apps, schema_editor):
    """Backfill existing users into the two application roles: admin or customer."""
    User = apps.get_model("accounts", "User")
    User.objects.filter(Q(is_staff=True) | Q(is_superuser=True)).update(role="admin")
    User.objects.exclude(Q(is_staff=True) | Q(is_superuser=True)).update(role="customer")


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="role",
            field=models.CharField(
                choices=[("admin", "Admin"), ("customer", "Customer")],
                db_index=True,
                default="customer",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="customerprofile",
            name="phone_number",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.RunPython(assign_initial_roles, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="user",
            index=models.Index(fields=["role", "is_active"], name="accounts_us_role_active_idx"),
        ),
    ]
