from __future__ import annotations

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Organization(models.Model):
    class Visibility(models.TextChoices):
        LISTED = "listed", "Listed"
        UNLISTED = "unlisted", "Unlisted"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    class MembershipPolicy(models.TextChoices):
        OPEN = "open", "Open"
        APPROVAL = "approval", "Approval required"
        CLOSED = "closed", "Closed"

    class Category(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        ENGINEERING_TECH = "engineering_tech", "Engineering & Tech"
        ARTS_MEDIA = "arts_media", "Arts & Media"
        SPORTS_WELLNESS = "sports_wellness", "Sports & Wellness"
        SOCIAL_COMMUNITY = "social_community", "Social & Community"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=120, unique=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.ACADEMIC,
        blank=True,
    )
    tagline = models.CharField(max_length=255, blank=True)
    logo_url = models.URLField(max_length=500, blank=True)
    cover_image_url = models.URLField(max_length=500, blank=True)
    contact_email = models.EmailField(max_length=254, blank=True)
    website_url = models.URLField(max_length=500, blank=True)
    visibility = models.CharField(
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.LISTED,
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    membership_policy = models.CharField(
        max_length=16,
        choices=MembershipPolicy.choices,
        default=MembershipPolicy.OPEN,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_organizations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        return self.name

    @property
    def is_archived(self) -> bool:
        return self.status == self.Status.ARCHIVED

    def clean(self) -> None:
        if self.status == self.Status.ARCHIVED and not self.pk:
            raise ValidationError("An organization cannot be created archived.")


class Membership(models.Model):
    class Role(models.TextChoices):
        MEMBER = "member", "Member"
        OFFICER = "officer", "Officer"

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        DECLINED = "declined", "Declined"
        LEFT = "left", "Left"
        REMOVED = "removed", "Removed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="organization_memberships",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    officer_title = models.CharField(max_length=120, blank=True)
    decision_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_decisions",
        null=True,
        blank=True,
    )
    decision_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_removals",
        null=True,
        blank=True,
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    role_changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_role_changes",
        null=True,
        blank=True,
    )
    role_changed_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_restorations",
        null=True,
        blank=True,
    )
    restored_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("organization__name", "user__display_name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "user"),
                name="organizations_membership_org_user_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(role="member") | models.Q(state="active"),
                name="organizations_officer_membership_active",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.organization}: {self.user}"

    @property
    def is_active(self) -> bool:
        return self.state == self.State.ACTIVE

    @property
    def is_officer(self) -> bool:
        return self.is_active and self.role == self.Role.OFFICER


class ContextOrganization(models.Model):
    """Explicit discovery association between an LTI context and an organization."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context = models.ForeignKey(
        "lti.LTIContext",
        on_delete=models.PROTECT,
        related_name="organization_associations",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="context_associations",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_context_organizations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("context", "organization"),
                name="organizations_context_org_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.context}: {self.organization}"
