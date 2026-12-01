"""Helpers shared by the badge test modules."""

from __future__ import annotations

from engage.accounts.models import User
from engage.badges.models import BadgeAward, BadgeClass
from engage.organizations.models import Organization


def earn_badge(learner: User, *, name: str, issuer: Organization | None = None) -> BadgeAward:
    """Give the learner a badge that is backed by a rule of its own.

    Args:
        learner: The student who earns the badge.
        name: Badge name. The description is "About <name>".
        issuer: Issuing club, or None for campus-wide.

    Returns:
        The award row.
    """
    badge = BadgeClass.objects.create(
        name=name,
        description=f"About {name}",
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS,
        issuer=issuer,
    )
    return BadgeAward.objects.create(badge=badge, user=learner)
