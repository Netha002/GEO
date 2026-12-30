"""User and CustomerProfile models for two-role multi-tenant SaaS accounts.

Exactly two application roles exist:
- `admin`: Platform administrator managing customers, plans, manual subscriptions,
  manual payments, monitoring oversight, and reports.
- `customer`: Tenant customer managing their own businesses, competitors, prompts,
  AI visibility monitoring, reports, and viewing their subscription.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager as DjangoUserManager
from django.core.mail import send_mail
from django.db import models
from django.urls import reverse
from django.utils import timezone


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


class AccessRequest(models.Model):
    """Prospective customer request reviewed by Admin prior to account provisioning."""

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_EXPIRED = "expired"
    STATUS_ACTIVATED = "activated"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending Review"),
        (STATUS_APPROVED, "Approved (Awaiting Activation)"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_EXPIRED, "Activation Expired"),
        (STATUS_ACTIVATED, "Activated"),
    ]

    full_name = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    business_name = models.CharField(max_length=200)
    website_url = models.URLField(max_length=500)
    industry_category = models.CharField(max_length=120)
    city = models.CharField(max_length=120)
    country = models.CharField(max_length=120, default="India")
    phone_number = models.CharField(max_length=32, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_access_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    provisioned_user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="origin_access_requests",
    )
    assigned_plan = models.ForeignKey(
        "subscriptions.SubscriptionPlan",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="access_requests",
    )
    billing_cycle = models.CharField(max_length=20, default="monthly")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_access_request"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.business_name} ({self.email}) — {self.get_status_display()}"


def hash_activation_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of an activation token (raw tokens are never stored in DB)."""
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


class AccountActivationToken(models.Model):
    """Single-use, expiring, SHA-256-hashed activation link token for password setup."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="activation_tokens",
    )
    access_request = models.ForeignKey(
        AccessRequest,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activation_tokens",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="issued_activation_tokens",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "accounts_activation_token"
        ordering = ["-created_at", "-id"]

    @property
    def is_valid(self) -> bool:
        return self.consumed_at is None and self.expires_at > timezone.now()

    def __str__(self) -> str:
        state = "used" if self.consumed_at else ("active" if self.is_valid else "expired")
        return f"ActivationToken for {self.user.email} ({state})"


def create_activation_token(
    user: User,
    *,
    created_by: User | None = None,
    access_request: AccessRequest | None = None,
    hours: int | None = None,
) -> tuple[AccountActivationToken, str]:
    """Invalidate any prior unused tokens for `user` and issue a fresh single-use hashed token."""
    now = timezone.now()
    ttl_hours = int(hours if hours is not None else getattr(settings, "ACCOUNT_ACTIVATION_TOKEN_HOURS", 72))
    AccountActivationToken.objects.filter(
        user=user,
        consumed_at__isnull=True,
        expires_at__gt=now,
    ).update(expires_at=now)

    raw_token = secrets.token_urlsafe(32)
    token_obj = AccountActivationToken.objects.create(
        user=user,
        access_request=access_request,
        token_hash=hash_activation_token(raw_token),
        expires_at=now + timedelta(hours=ttl_hours),
        created_by=created_by,
    )
    return token_obj, raw_token


def build_activation_url(request, raw_token: str) -> str:
    path = reverse("accounts:activate_account", args=[raw_token])
    if request is not None:
        return request.build_absolute_uri(path)
    base = (getattr(settings, "SITE_BASE_URL", "http://localhost:8000") or "http://localhost:8000").rstrip("/")
    return f"{base}{path}"


def send_activation_email(request, user: User, raw_token: str, *, plan_name: str = "") -> str:
    """Send a secure single-use activation link email. Never includes any password."""
    ttl_hours = int(getattr(settings, "ACCOUNT_ACTIVATION_TOKEN_HOURS", 72))
    activation_url = build_activation_url(request, raw_token)
    plan_line = f"Your account has been provisioned with the {plan_name} plan.\n\n" if plan_name else ""
    body = (
        f"Hello {user.display_name},\n\n"
        f"Your GEO Intelligence Platform account is ready. {plan_line}"
        f"Set your password and activate your account using this single-use link "
        f"(expires in {ttl_hours} hours):\n\n"
        f"{activation_url}\n\n"
        f"If you did not request this account, you can safely ignore this email."
    )
    send_mail(
        subject="Activate your GEO Intelligence Platform account",
        message=body,
        from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@geointelligence.local"),
        recipient_list=[user.email],
        fail_silently=False,
    )
    return activation_url
