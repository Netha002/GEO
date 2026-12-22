from django.apps import AppConfig
from django.db.models.signals import pre_delete


def _preserve_business_subscription_scope(sender, instance, **kwargs):
    """Ensure deleting a Business via any path (view, ORM, Django admin) never turns
    its business-specific subscriptions into account-wide subscriptions.

    Delegates to the idempotent shared service so view and Django Admin deletions
    (which pass actor/ip_address before calling delete) do not produce duplicate history
    or audit log records, while direct ORM deletions still deactivate and log cleanly.
    """
    from apps.subscriptions.services import deactivate_subscriptions_for_deleted_business

    deactivate_subscriptions_for_deleted_business(
        instance,
        actor=None,
        ip_address=None,
        source="orm_signal",
    )


class SubscriptionsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.subscriptions"

    def ready(self) -> None:
        from apps.businesses.models import Business

        pre_delete.connect(
            _preserve_business_subscription_scope,
            sender=Business,
            dispatch_uid="subscriptions.preserve_business_subscription_scope",
        )
