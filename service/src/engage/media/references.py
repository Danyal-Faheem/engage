"""Whether a club, event, series or badge still uses a media asset.

The badge service and the media purge both ask this question, so it lives here. It imports only
models, which keeps the badge service free of an import cycle with the media service.
"""

from __future__ import annotations

import uuid

from django.db.models import Q

from engage.badges.models import BadgeClass
from engage.events.models import Event, EventSeries
from engage.organizations.models import Organization


def is_referenced(asset_id: uuid.UUID) -> bool:
    """Check whether a club, event, series or badge still uses an asset.

    Args:
        asset_id: The primary key of the asset to check.

    Returns:
        True when an organization, an event, an event series or a badge points at the asset.
    """
    in_organization = Organization.objects.filter(Q(logo_id=asset_id) | Q(cover_id=asset_id))
    return (
        in_organization.exists()
        or Event.objects.filter(cover_id=asset_id).exists()
        or EventSeries.objects.filter(cover_id=asset_id).exists()
        or BadgeClass.objects.filter(image_id=asset_id).exists()
    )
