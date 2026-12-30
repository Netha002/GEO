from django.urls import path
from apps.dashboard import views

app_name = "dashboard"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("visibility/", views.visibility_index, name="visibility_index"),
    path("visibility/<int:business_id>/", views.visibility_workspace, name="visibility"),
    path("switch/<int:business_id>/", views.switch_business, name="switch_business"),
    path("<int:business_id>/runs/<int:run_id>/questions/<int:prompt_id>/", views.question_answer_detail, name="question_detail"),
    path("<int:business_id>/competitors/", views.competitor_analytics, name="competitors"),
    path("<int:business_id>/citations/", views.citation_analytics, name="citations"),
]
