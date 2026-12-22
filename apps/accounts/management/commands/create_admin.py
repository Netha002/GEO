"""Management command to bootstrap an initial Admin role account without hardcoded passwords."""
from __future__ import annotations

import getpass
import os
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import CustomerProfile, User


class Command(BaseCommand):
    help = "Create an initial Admin account (role=admin) securely via prompt or environment variable."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True, help="Admin username")
        parser.add_argument("--email", required=True, help="Admin email address")
        parser.add_argument("--first-name", default="Platform", help="First name")
        parser.add_argument("--last-name", default="Admin", help="Last name")
        parser.add_argument(
            "--password-env",
            default="",
            help="Optional environment variable name holding the admin password (never pass raw password on CLI).",
        )

    def handle(self, *args, **options):
        username = options["username"].strip()
        email = options["email"].strip().lower()
        pw_env = (options.get("password_env") or "").strip()

        if User.objects.filter(username__iexact=username).exists() or User.objects.filter(email__iexact=email).exists():
            raise CommandError("An account with that username or email already exists.")

        if pw_env:
            password = os.getenv(pw_env, "")
            if not password:
                raise CommandError(f"Environment variable '{pw_env}' is empty or unset.")
        else:
            password = getpass.getpass("Admin password: ")
            confirm = getpass.getpass("Confirm admin password: ")
            if password != confirm:
                raise CommandError("Passwords do not match.")

        candidate_user = User(
            username=username,
            email=email,
            first_name=options["first_name"],
            last_name=options["last_name"],
            role=User.ROLE_ADMIN,
        )
        try:
            validate_password(password, user=candidate_user)
        except ValidationError as exc:
            raise CommandError("Password does not meet security requirements:\n- " + "\n- ".join(exc.messages)) from exc

        user = User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
            first_name=options["first_name"],
            last_name=options["last_name"],
        )
        CustomerProfile.objects.get_or_create(user=user)
        self.stdout.write(
            self.style.SUCCESS(f"Created Admin account '{user.username}' ({user.email}) with role={user.role}.")
        )
