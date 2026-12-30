from django.urls import path
from apps.prompts import views

app_name = "prompts"

urlpatterns = [
    path("", views.prompt_index, name="index"),
    path("<int:business_id>/", views.prompt_list, name="list"),
    path("<int:business_id>/generate/", views.prompt_generate, name="generate"),
    path("<int:business_id>/add/", views.prompt_create, name="create"),
    path("<int:business_id>/<int:prompt_id>/edit/", views.prompt_edit, name="edit"),
    path("<int:business_id>/<int:prompt_id>/toggle/", views.prompt_toggle, name="toggle"),
    path("<int:business_id>/<int:prompt_id>/delete/", views.prompt_delete, name="delete"),
    path("<int:business_id>/approve/", views.prompt_approve_set, name="approve"),
]
