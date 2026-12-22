"""User and CustomerProfile models for two-role multi-tenant SaaS accounts.

Exactly two application roles exist:
- `admin`: Platform administrator managing customers, plans, manual subscriptions,
  manual payments, monitoring oversight, and reports.
- `customer`: Tenant customer managing their own businesses, competitors, prompts,
  AI visibility monitoring, reports, and viewing their subscription.
"""
from __future__ import annotations

import uuid
from django.contrib.auth.models import AbstractUser, UserManager as DjangoUserManager
from django.db import models


class AppUserManager(DjangoUserManager):
    """Custom manager ensuring `createsuperuser` receives the Admin application role.

    Ordinary `create_user` calls always default to the Customer role unless `role` is
    explicitly provided. No Super Admin application role exists.
    """

    def create_user(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", User.ROLE_CUSTOMER)
        return super().create_user(username, email=email, password=password, **extra_fields)

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields["role"] = User.ROLE_ADMIN
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return super().create_superuser(username, email=email, password=password, **extra_fields)


class User(AbstractUser):
    """Custom SaaS user model with unique email, immutable UUID, and strict two-role access."""

    ROLE_ADMIN = "admin"
    ROLE_CUSTOMER = "customer"
    ROLE_CHOICES = [
        (ROLE_ADMIN, "Admin"),
        (ROLE_CUSTOMER, "Customer"),
    ]

    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    email = models.EmailField(unique=True)
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default=ROLE_CUSTOMER,
        db_index=True,
    )

    objects = AppUserManager()

    REQUIRED_FIELDS = ["email"]

    class Meta:
        db_table = "accounts_user"
        indexes = [
            models.Index(fields=["email"], name="accounts_us_email_74c8d6_idx"),
            models.Index(fields=["role", "is_active"], name="accounts_us_role_active_idx"),
        ]

    @property
    def is_admin_role(self) -> bool:
        return self.role == self.ROLE_ADMIN

    @property
    def is_customer_role(self) -> bool:
        return self.role == self.ROLE_CUSTOMER

    @property
    def display_name(self) -> str:
        return self.get_full_name().strip() or self.username

    def __str__(self) -> str:
        return self.email or self.username


class CustomerProfile(models.Model):
    """Tenant account settings, contact metadata, and legacy fallback plan metadata."""

    PLAN_STARTER = "starter"
    PLAN_GROWTH = "growth"
    PLAN_AGENCY = "agency"
    PLAN_CHOICES = [
        (PLAN_STARTER, "Starter"),
        (PLAN_GROWTH, "Growth"),
        (PLAN_AGENCY, "Agency"),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    company_name = models.CharField(max_length=200, blank=True)
    job_title = models.CharField(max_length=120, blank=True)
    phone_number = models.CharField(max_length=32, blank=True)
    plan_tier = models.CharField(max_length=32, choices=PLAN_CHOICES, default=PLAN_STARTER)
    timezone_name = models.CharField(max_length=64, default="Asia/Kolkata")
    receive_monthly_reports = models.BooleanField(default=True)
    max_businesses = models.PositiveIntegerField(default=10)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_customer_profile"

    def __str__(self) -> str:
        return f"{self.user.username} ({self.plan_tier})"
