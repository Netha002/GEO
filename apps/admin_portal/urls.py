from django.urls import path
from apps.admin_portal import ai_usage_views, credit_views, google_integration_views, views

app_name = "admin_portal"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),

    # Customer management & access requests
    path("customers/", views.customer_list, name="customers"),
    path("customers/requests/", views.access_requests_list, name="access_requests"),
    path("customers/requests/<int:req_id>/approve/", views.access_request_approve, name="access_request_approve"),
    path("customers/requests/<int:req_id>/reject/", views.access_request_reject, name="access_request_reject"),
    path("customers/requests/<int:req_id>/resend/", views.access_request_resend, name="access_request_resend"),
    path("customers/new/", views.customer_create, name="customer_create"),
    path("customers/<int:user_id>/", views.customer_detail, name="customer_detail"),
    path("customers/<int:user_id>/edit/", views.customer_edit, name="customer_edit"),
    path("customers/<int:user_id>/toggle-status/", views.customer_toggle_status, name="customer_toggle_status"),

    # Subscription plan management
    path("plans/", views.plan_list, name="plans"),
    path("plans/new/", views.plan_create, name="plan_create"),
    path("plans/<int:plan_id>/edit/", views.plan_edit, name="plan_edit"),
    path("plans/<int:plan_id>/toggle/", views.plan_toggle, name="plan_toggle"),
    path("plans/<int:plan_id>/delete/", views.plan_delete, name="plan_delete"),

    # Manual subscription assignment & lifecycle
    path("subscriptions/", views.subscription_list, name="subscriptions"),
    path("subscriptions/assign/", views.subscription_assign, name="subscription_assign"),
    path("subscriptions/<int:subscription_id>/", views.subscription_detail, name="subscription_detail"),
    path("subscriptions/<int:subscription_id>/change/", views.subscription_change, name="subscription_change"),
    path("subscriptions/<int:subscription_id>/deactivate/", views.subscription_deactivate, name="subscription_deactivate"),

    # Manual payment management
    path("payments/", views.payment_list, name="payments"),
    path("payments/record/", views.payment_record, name="payment_record"),
    path("payments/<int:payment_id>/", views.payment_update, name="payment_update"),

    # Monitoring oversight (read-only)
    path("monitoring/", views.monitoring_oversight, name="monitoring"),
    path("monitoring/runs/<int:run_id>/", views.monitoring_run_detail, name="monitoring_run_detail"),

    # Admin reports & CSV export
    path("reports/", views.admin_reports, name="reports"),
    path("reports/export/<str:report_type>/", views.admin_reports_export_csv, name="reports_export_csv"),

    # Audit log & Admin profile settings
    path("audit-log/", views.audit_log_view, name="audit_log"),
    path("settings/", views.admin_settings, name="settings"),

    # AI Usage, Provider Pricing, Budgets & Spending Controls
    path("ai-usage/", ai_usage_views.ai_usage_overview, name="ai_usage"),
    path("ai-usage/provider-management/", ai_usage_views.ai_provider_management, name="ai_provider_management"),
    path("ai-usage/provider-management/<str:provider>/toggle/", ai_usage_views.ai_provider_toggle, name="ai_provider_toggle"),
    path("ai-usage/customers/", ai_usage_views.ai_usage_customers, name="ai_usage_customers"),
    path("ai-usage/providers/", ai_usage_views.ai_usage_providers, name="ai_usage_providers"),
    path("ai-usage/budgets/", ai_usage_views.ai_usage_budgets, name="ai_usage_budgets"),
    path("ai-usage/pricing/", ai_usage_views.ai_usage_pricing, name="ai_usage_pricing"),
    path("ai-usage/pricing/<int:rule_id>/toggle/", ai_usage_views.ai_usage_pricing_toggle, name="ai_usage_pricing_toggle"),
    path("ai-usage/alerts/<int:alert_id>/ack/", ai_usage_views.ai_usage_alert_ack, name="ai_usage_alert_ack"),
    path("ai-usage/logs/<int:log_id>/adjust/", ai_usage_views.ai_usage_adjust_log, name="ai_usage_adjust_log"),
    path("ai-usage/export/<str:export_kind>/", ai_usage_views.ai_usage_export_csv, name="ai_usage_export_csv"),

    # AI Answer Credit Management (kept distinct from internal provider USD/INR costs)
    path("ai-credits/", credit_views.ai_credits_overview, name="ai_credits"),
    path("ai-credits/customers/", credit_views.ai_credits_customers, name="ai_credits_customers"),
    path("ai-credits/transactions/", credit_views.ai_credits_transactions, name="ai_credits_transactions"),
    path("ai-credits/rates/", credit_views.ai_credits_rates, name="ai_credits_rates"),
    path("ai-credits/rates/<int:rate_id>/toggle/", credit_views.ai_credits_rate_toggle, name="ai_credits_rate_toggle"),
    path("ai-credits/adjust/", credit_views.ai_credits_adjust, name="ai_credits_adjust"),

    # Google Integrations Oversight (no access to customer metrics/queries)
    path("google-integrations/", google_integration_views.google_integrations_settings, name="google_integrations"),
]
