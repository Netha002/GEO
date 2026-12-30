from django.urls import path
from apps.businesses import views

app_name = "businesses"

urlpatterns = [
    path("", views.business_list, name="list"),
    path("create/", views.business_create, name="create"),
    path("competitors/", views.competitor_index, name="competitors_index"),
    path("competitors/add/", views.competitor_create_index, name="competitor_create_index"),
    path("<int:business_id>/", views.business_detail, name="detail"),
    path("<int:business_id>/edit/", views.business_edit, name="edit"),
    path("<int:business_id>/delete/", views.business_delete, name="delete"),
    path("<int:business_id>/services/add/", views.service_add, name="service_add"),
    path("<int:business_id>/services/<int:service_id>/delete/", views.service_delete, name="service_delete"),
    path("<int:business_id>/aliases/add/", views.alias_add, name="alias_add"),
    path("<int:business_id>/aliases/<int:alias_id>/delete/", views.alias_delete, name="alias_delete"),
    path("<int:business_id>/competitors/", views.competitor_list, name="competitors"),
    path("<int:business_id>/competitors/add/", views.competitor_create, name="competitor_create"),
    path("<int:business_id>/competitors/<int:competitor_id>/edit/", views.competitor_edit, name="competitor_edit"),
    path("<int:business_id>/competitors/<int:competitor_id>/delete/", views.competitor_delete, name="competitor_delete"),
]
