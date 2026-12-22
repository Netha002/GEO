from django.urls import path
from apps.admin_portal import views

app_name = "admin_portal"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),

    # Customer management
    path("customers/", views.customer_list, name="customers"),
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
]
