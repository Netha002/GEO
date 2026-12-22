from django.db import migrations, models


def backfill_subscription_scope(apps, schema_editor):
    """Backfill explicit scope and business name snapshot for existing subscriptions.

    Preserves all subscription, payment, and audit records without deleting any data.
    """
    CustomerSubscription = apps.get_model("subscriptions", "CustomerSubscription")
    for sub in CustomerSubscription.objects.select_related("business").filter(business__isnull=False):
        updates = []
        if sub.scope != "business":
            sub.scope = "business"
            updates.append("scope")
        if not sub.business_name_snapshot and sub.business is not None:
            sub.business_name_snapshot = sub.business.name
            updates.append("business_name_snapshot")
        if updates:
            sub.save(update_fields=updates)


class Migration(migrations.Migration):
    dependencies = [
        ("subscriptions", "0002_seed_default_plans"),
    ]

    operations = [
        migrations.AddField(
            model_name="customersubscription",
            name="scope",
            field=models.CharField(
                choices=[("account", "Account-Wide"), ("business", "Business-Specific")],
                db_index=True,
                default="account",
                help_text="Explicit scope; prevents deleted business-specific subscriptions from becoming account-wide.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="customersubscription",
            name="business_name_snapshot",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Preserved business name snapshot for business-specific subscriptions if the business is deleted.",
                max_length=255,
            ),
        ),
        migrations.RunPython(backfill_subscription_scope, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="customersubscription",
            index=models.Index(
                fields=["customer", "scope", "is_current", "status"],
                name="sub_cust_sc_cur_st_idx",
            ),
        ),
    ]
