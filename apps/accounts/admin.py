from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from apps.accounts.models import CustomerProfile, User

# Ensure Django's built-in admin site also honors the two-role model (no customer access).
admin.site.has_permission = lambda request: bool(
    request.user.is_authenticated
    and request.user.is_active
    and getattr(request.user, "role", None) == User.ROLE_ADMIN
)


class CustomerProfileInline(admin.StackedInline):
    model = CustomerProfile
    can_delete = False


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    inlines = [CustomerProfileInline]
    list_display = ("username", "email", "first_name", "last_name", "role", "is_active", "date_joined")
    list_filter = ("role", "is_active")
    fieldsets = DjangoUserAdmin.fieldsets + (
        ("Application Role", {"fields": ("role",)}),
    )

    def save_model(self, request, obj, form, change):
        # Keep Django admin staff flag aligned with the two-role application model.
        if obj.role == User.ROLE_ADMIN:
            obj.is_staff = True
        else:
            obj.is_staff = False
            obj.is_superuser = False
        super().save_model(request, obj, form, change)
