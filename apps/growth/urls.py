from django.urls import path
from apps.growth import views

app_name = "growth"

urlpatterns = [
    path("", views.growth_index, name="index"),
    path("<int:business_id>/", views.growth_overview, name="overview"),
    path("<int:business_id>/plan/", views.growth_plan, name="plan"),
    path("<int:business_id>/assistant/", views.assistant, name="assistant"),
    path("<int:business_id>/targets/", views.targets, name="targets"),
    path("<int:business_id>/targets/generate/", views.targets_generate, name="targets_generate"),
    path("<int:business_id>/targets/<int:target_id>/action/", views.target_action, name="target_action"),
    path("<int:business_id>/targets/<int:target_id>/edit/", views.target_edit, name="target_edit"),
    path("<int:business_id>/roadmap/", views.roadmap, name="roadmap"),
    path("<int:business_id>/roadmap/generate/", views.roadmap_generate, name="roadmap_generate"),
    path("<int:business_id>/tasks/", views.tasks, name="tasks"),
    path("<int:business_id>/tasks/<int:task_id>/", views.task_detail, name="task_detail"),
    path("<int:business_id>/tasks/<int:task_id>/status/", views.task_update_status, name="task_update_status"),
    path("<int:business_id>/tasks/<int:task_id>/draft/", views.task_generate_draft, name="task_generate_draft"),
    path("<int:business_id>/drafts/<int:draft_id>/edit/", views.draft_edit, name="draft_edit"),
    path("<int:business_id>/progress/", views.progress, name="progress"),
]
