"""Models for badge classes, the awards students earn, and the nightly evaluator's day markers."""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from engage.events.models import Event
from engage.media.models import MediaAsset
from engage.organizations.models import Organization

BADGE_DESCRIPTION_MAX_LENGTH = 1000


class BadgeClass(models.Model):
    """A badge students can earn, and the rule that earns it.

    The issuer is a club, or blank for a campus-wide badge. A club badge counts only that club's
    activity. Deactivating a badge stops new awards; awards already given stay on the record.
    """

    class RuleType(models.TextChoices):
        """What a student must do to earn the badge."""

        ATTENDED_EVENTS = "attended_events", "Checked in to events"
        OFFICER_TERM = "officer_term", "Officer in terms"
        MEMBER_TERMS = "member_terms", "Club member in terms"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    description = models.TextField(
        blank=True,
        default="",
        validators=[MaxLengthValidator(BADGE_DESCRIPTION_MAX_LENGTH)],
    )
    # A club logo upload serves as the badge image. The image is optional: without one the record
    # shows the badge name alone.
    image = models.ForeignKey(
        MediaAsset,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="badge_classes",
        limit_choices_to={"kind": MediaAsset.Kind.ORG_LOGO},
    )
    issuer = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="badge_classes",
        limit_choices_to={"kind": Organization.Kind.CLUB},
    )
    rule_type = models.CharField(max_length=32, choices=RuleType.choices)
    rule_count = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    # Only the attended-events rule can name a category. Blank means any category.
    rule_category = models.CharField(
        max_length=32,
        choices=Event.Category.choices,
        blank=True,
        default="",
    )
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="badge_classes_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [
            models.CheckConstraint(
                condition=Q(rule_count__gte=1),
                name="badges_class_rule_count_positive",
            ),
            models.CheckConstraint(
                condition=Q(rule_category="") | Q(rule_type="attended_events"),
                name="badges_class_category_only_for_events",
            ),
        ]

    def __str__(self) -> str:
        """Return the badge name."""
        return self.name

    def clean(self) -> None:
        """Check the rule combination and the issuer kind.

        Raises:
            ValidationError: If a category is set for a rule other than attended events, or the
                issuer is not a club.
        """
        super().clean()
        errors: dict[str, Any] = {}
        if self.rule_category and self.rule_type != self.RuleType.ATTENDED_EVENTS:
            errors["rule_category"] = "A category applies only to the checked-in events rule."
        issuer = self.issuer
        if issuer is not None and issuer.kind != Organization.Kind.CLUB:
            errors["issuer"] = "A badge can only be issued by a club."
        if errors:
            raise ValidationError(errors)


class BadgeAward(models.Model):
    """One badge given to one student. Revoked awards keep their row but never show.

    ``evidence`` holds the ids that the rule counted, as strings: attendance ids for the events
    rule, and term ids for the officer and membership rules. Only the first ``rule_count`` are kept.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    badge = models.ForeignKey(BadgeClass, on_delete=models.PROTECT, related_name="awards")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="badge_awards",
    )
    awarded_at = models.DateTimeField(default=timezone.now)
    evidence = models.JSONField(default=dict, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("awarded_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("badge", "user"),
                name="badges_award_badge_user_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the badge and the student."""
        return f"{self.badge} for {self.user_id}"

    @property
    def is_revoked(self) -> bool:
        """Check whether staff have revoked the award.

        Returns:
            True when ``revoked_at`` is set.
        """
        return self.revoked_at is not None


class BadgeEvaluationRun(models.Model):
    """The campus day the nightly badge evaluator works through.

    One row per day. The worker inserts it before evaluating. ``finished_at`` is set only when
    every badge was reached, so a pass that stopped at the award cap resumes on the next loop.
    """

    day = models.DateField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        """Return the day that was evaluated."""
        return f"Badge evaluation {self.day.isoformat()}"
