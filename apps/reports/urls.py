from django.urls import path
from apps.reports import views

app_name = "reports"

urlpatterns = [
    path("<int:business_id>/", views.report_list, name="list"),
    path("<int:business_id>/generate/", views.report_generate, name="generate"),
    path("<int:business_id>/<int:report_id>/", views.report_detail, name="detail"),
    path("<int:business_id>/<int:report_id>/download/", views.report_download, name="download"),
]
