"""Models for uploaded images that organizations use as a logo or cover."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class MediaAsset(models.Model):
    """A processed image uploaded for one organization.

    The file is always the re-encoded output of ``engage.media.services``; the original upload is
    never stored. ``orphaned_at`` is set when an organization stops using the asset, and the purge
    command deletes unreferenced assets 30 days after that (or after creation, if never used).
    """

    class Kind(models.TextChoices):
        """Where an uploaded image is shown."""

        ORG_LOGO = "org_logo", "Organization logo"
        ORG_COVER = "org_cover", "Organization cover"
        EVENT_COVER = "event_cover", "Event cover"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=32, choices=Kind.choices)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="media_assets",
    )
    file = models.FileField(max_length=255)
    content_type = models.CharField(max_length=32)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    bytes = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    alt_text = models.CharField(max_length=500, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="media_uploads",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    orphaned_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "id")

    def __str__(self) -> str:
        """Return the asset kind and its organization."""
        return f"{self.get_kind_display()} for {self.organization_id}"

    @property
    def url(self) -> str:
        """Return the public URL of the stored file.

        Returns:
            The ``/media/`` path for filesystem storage, or the storage backend's URL.
        """
        return str(self.file.url)
