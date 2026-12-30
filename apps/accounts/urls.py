from django.urls import path
from apps.accounts import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.AccountLoginView.as_view(), name="login"),
    path("logout/", views.AccountLogoutView.as_view(), name="logout"),
    path("register/", views.register_view, name="register"),
    path("request-access/", views.request_access_view, name="request_access"),
    path("activate/<str:token>/", views.activate_account_view, name="activate_account"),
    path("settings/", views.settings_view, name="settings"),
    path("subscription/", views.subscription_view, name="subscription"),
    path("ai-credits/", views.ai_credits_view, name="ai_credits"),
    path("ai-usage/", views.ai_usage_view, name="ai_usage"),
]
