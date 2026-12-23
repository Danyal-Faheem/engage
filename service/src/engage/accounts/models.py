"""User accounts models and custom manager."""

from __future__ import annotations

import uuid
from typing import ClassVar

from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models


class UserManager(BaseUserManager["User"]):
    """Custom manager for the custom User model with email authentication."""

    use_in_migrations = True

    def create_user(
        self, email: str | None = None, password: str | None = None, **extra_fields: object
    ) -> User:
        """Create and persist a standard User.

        Args:
            email: User's primary email address.
            password: Raw password string, or None.
            **extra_fields: Additional fields for the User model.

        Returns:
            The created User instance.
        """
        user = self.model(email=self.normalize_email(email) if email else None, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(
        self, email: str, password: str | None = None, **extra_fields: object
    ) -> User:
        """Create and persist a superuser with admin privileges.

        Args:
            email: Superuser's email address.
            password: Raw password string, or None.
            **extra_fields: Additional fields for the User model.

        Returns:
            The created superuser User instance.

        Raises:
            ValueError: If is_staff or is_superuser flags are set to False.
        """
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True")
        return self.create_user(email=email, password=password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom User model representing campus users, identified by UUID and email."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True, null=True, blank=True)
    display_name = models.CharField(max_length=255, blank=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    share_course_signals = models.BooleanField(default=True)
    date_joined = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Set while an account that an import made waits for its first sign-in. Until then the person
    # is in their clubs, but gets no messages and is in no course space.
    unclaimed_since = models.DateTimeField(null=True, blank=True, db_index=True)
    # The account of the same person that this one was joined to when they signed in. This one is
    # closed since then. What a join does not move stays here, so an export and an erasure of the
    # other account cover this one too.
    joined_into = models.ForeignKey(
        "self",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        editable=False,
        related_name="joined_accounts",
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    def __str__(self) -> str:
        """Return the user display name, email, or string primary key."""
        if self.deleted_at is not None:
            return "Former member"
        return self.display_name or self.email or str(self.pk)


class ErasureRequest(models.Model):
    """Audit and tracking record for personal data erasure / account tombstoning."""

    class Status(models.TextChoices):
        """Lifecycle state for a user erasure request."""

        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="erasure_requests",
    )
    requested_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="erasure_requests_initiated",
    )
    reason = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-requested_at", "id")

    def __str__(self) -> str:
        """Return a safe summary string without exposing user PII."""
        return f"ErasureRequest {self.id} ({self.status})"
