from django.contrib import admin
from apps.subscriptions.models import (
    AdminAuditLog,
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    PaymentHistory,
    ProviderCreditRate,
    SubscriptionHistory,
    SubscriptionPayment,
    SubscriptionPlan,
)


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "monthly_price", "annual_price", "max_businesses", "max_questions_per_business", "monitoring_frequency_days", "is_active")
    list_filter = ("is_active",)


@admin.register(CustomerSubscription)
class CustomerSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("customer", "scope", "business", "business_name_snapshot", "plan_name_snapshot", "billing_cycle", "subscription_amount", "start_date", "expiry_date", "status", "payment_status", "is_current")
    list_filter = ("scope", "status", "payment_status", "is_current")


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "customer", "subscription", "amount", "payment_date", "payment_method", "status", "is_received")
    list_filter = ("status", "is_received", "payment_method")


@admin.register(ProviderCreditRate)
class ProviderCreditRateAdmin(admin.ModelAdmin):
    list_display = ("provider", "model", "operation_type", "search_mode", "version_label", "credits_per_unit", "is_active", "is_placeholder", "effective_from", "effective_to")
    list_filter = ("provider", "operation_type", "search_mode", "is_active", "is_placeholder")
    search_fields = ("model", "version_label")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CreditBalance)
class CreditBalanceAdmin(admin.ModelAdmin):
    list_display = ("customer", "scope", "business_name_snapshot", "period_start", "period_end", "granted_credits", "bonus_credits", "reserved_credits", "consumed_credits", "expired_credits", "available_credits", "is_expired")
    list_filter = ("scope", "is_expired")
    search_fields = ("customer__email", "customer__username", "business_name_snapshot")
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CreditTransaction)
class CreditTransactionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "customer", "business_name_snapshot", "transaction_type", "provider", "credit_amount", "previous_balance", "resulting_balance", "idempotency_key")
    list_filter = ("transaction_type", "provider")
    search_fields = ("customer__email", "customer__username", "business_name_snapshot", "idempotency_key", "reason")
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(SubscriptionHistory)
admin.site.register(PaymentHistory)
admin.site.register(AdminAuditLog)
