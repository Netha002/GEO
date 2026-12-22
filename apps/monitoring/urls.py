from django.urls import path
from apps.monitoring import views

app_name = "monitoring"

urlpatterns = [
    path("<int:business_id>/", views.execution_center, name="execution"),
    path("<int:business_id>/start/", views.start_monitoring, name="start"),
    path("<int:business_id>/schedule/", views.update_schedule, name="schedule"),
    path("<int:business_id>/history/", views.run_history, name="history"),
    path("<int:business_id>/runs/<int:run_id>/", views.run_detail, name="run_detail"),
    path("<int:business_id>/runs/<int:run_id>/progress/", views.run_progress_partial, name="run_progress"),
]
