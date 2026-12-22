from django.contrib import admin
from django.db import transaction

from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor
from apps.subscriptions.services import deactivate_subscriptions_for_deleted_business, get_client_ip


class BusinessServiceInline(admin.TabularInline):
    model = BusinessService
    extra = 1


class BrandAliasInline(admin.TabularInline):
    model = BrandAlias
    extra = 1


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "category", "city", "normalized_domain", "is_active", "is_demo_data")
    list_filter = ("category", "country", "is_active", "is_demo_data")
    search_fields = ("name", "normalized_domain", "city")
    inlines = [BusinessServiceInline, BrandAliasInline]

    def delete_model(self, request, obj):
        ip_address = get_client_ip(request)
        with transaction.atomic():
            deactivate_subscriptions_for_deleted_business(
                obj,
                actor=request.user,
                ip_address=ip_address,
                source="django_admin",
            )
            super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        ip_address = get_client_ip(request)
        with transaction.atomic():
            business_ids = list(queryset.values_list("pk", flat=True))
            for business in Business.objects.filter(pk__in=business_ids):
                deactivate_subscriptions_for_deleted_business(
                    business,
                    actor=request.user,
                    ip_address=ip_address,
                    source="django_admin",
                )
            super().delete_queryset(request, queryset)


@admin.register(Competitor)
class CompetitorAdmin(admin.ModelAdmin):
    list_display = ("name", "business", "normalized_domain", "location", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "normalized_domain")
