from django.contrib import admin
from apps.subscriptions.models import (
    AdminAuditLog,
    CustomerSubscription,
    PaymentHistory,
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


admin.site.register(SubscriptionHistory)
admin.site.register(PaymentHistory)
admin.site.register(AdminAuditLog)
