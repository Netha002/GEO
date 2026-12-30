from django.urls import path
from apps.google_integrations import views

app_name = "google_integrations"

urlpatterns = [
    path("connections/", views.connections_index, name="connections_index"),
    path("connections/<int:business_id>/", views.connections, name="connections"),
    path("oauth/<str:service_type>/start/<int:business_id>/", views.oauth_start, name="oauth_start"),
    path("oauth/<str:service_type>/callback/", views.oauth_callback, name="oauth_callback"),

    # Google Search Console
    path("gsc/", views.gsc_dashboard_index, name="gsc_dashboard_index"),
    path("gsc/<int:business_id>/select-property/", views.gsc_select_property, name="gsc_select_property"),
    path("gsc/<int:business_id>/sync/", views.gsc_sync, name="gsc_sync"),
    path("gsc/<int:business_id>/disconnect/", views.gsc_disconnect, name="gsc_disconnect"),
    path("gsc/<int:business_id>/dashboard/", views.gsc_dashboard, name="gsc_dashboard"),

    # Google Business Profile (read-only)
    path("gbp/", views.gbp_dashboard_index, name="gbp_dashboard_index"),
    path("gbp/<int:business_id>/select-location/", views.gbp_select_location, name="gbp_select_location"),
    path("gbp/<int:business_id>/sync/", views.gbp_sync, name="gbp_sync"),
    path("gbp/<int:business_id>/disconnect/", views.gbp_disconnect, name="gbp_disconnect"),
    path("gbp/<int:business_id>/dashboard/", views.gbp_dashboard, name="gbp_dashboard"),
]
