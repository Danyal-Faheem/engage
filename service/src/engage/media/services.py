"""Image upload validation, re-encoding, and purging of unreferenced media assets.

An upload is read into memory (at most ``MAX_UPLOAD_BYTES``), its format is taken from its magic
bytes rather than its name, and it is decoded by Pillow with a pixel cap. Only the re-encoded
pixels are stored, so EXIF, XMP, ICC and any trailing data in the original file are never kept.
"""

from __future__ import annotations

import hashlib
import io
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from PIL import Image, ImageOps, features

from engage.accounts.models import User
from engage.audit.services import record
from engage.badges.models import BadgeClass
from engage.organizations.models import Organization
from engage.organizations.services import can_manage_organization

from .models import MediaAsset

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000
LOGO_MAX_SIDE = 256
COVER_MAX_WIDTH = 1280
ALT_TEXT_MAX_LENGTH = 500
ORPHAN_RETENTION = timedelta(days=30)
GC_BATCH_SIZE = 500
WEBP_QUALITY = 85

# Pillow only decodes these formats, so no other plugin (EPS needs Ghostscript) can run.
_DECODABLE_FORMATS = ["PNG", "JPEG", "WEBP", "GIF"]

_NOT_AN_IMAGE = "Upload a PNG, JPEG, WebP or GIF image."
_TOO_LARGE = "This image is too large. Use one under 16 megapixels."
_TOO_BIG_BYTES = "Images must be 5 MB or smaller."

# Applies to every Pillow open in this process, so a decode of a larger image fails with a
# DecompressionBombError instead of allocating memory.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


@dataclass(frozen=True)
class EncodedImage:
    """Re-encoded image bytes and the metadata stored with them.

    Attributes:
        data: The encoded file contents.
        extension: File extension, without the dot.
        content_type: MIME type served with the file.
        width: Pixel width of the encoded image.
        height: Pixel height of the encoded image.
    """

    data: bytes
    extension: str
    content_type: str
    width: int
    height: int


def _sniff_format(data: bytes) -> str | None:
    """Identify an image format from its leading bytes.

    Args:
        data: The uploaded file contents.

    Returns:
        The Pillow format name, or None when the bytes start with no supported signature.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return None


def _read_bounded(upload: UploadedFile) -> bytes:
    """Read an upload, refusing anything over ``MAX_UPLOAD_BYTES``.

    Args:
        upload: The uploaded file.

    Returns:
        The file contents.

    Raises:
        ValidationError: If the file is empty or larger than the limit.
    """
    if upload.size is not None and upload.size > MAX_UPLOAD_BYTES:
        raise ValidationError(_TOO_BIG_BYTES)
    upload.seek(0)
    data = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError(_TOO_BIG_BYTES)
    if not data:
        raise ValidationError(_NOT_AN_IMAGE)
    return data


def _decode(data: bytes, expected_format: str) -> Image.Image:
    """Open and fully decode a single-frame image, rejecting anything Pillow cannot handle.

    Args:
        data: The file contents, already checked against the size limit.
        expected_format: The format the leading bytes announced.

    Returns:
        The decoded image, with EXIF orientation applied.

    Raises:
        ValidationError: If the file is not a valid image, is too large in pixels, or is animated.
    """
    try:
        image = Image.open(io.BytesIO(data), formats=_DECODABLE_FORMATS)
    except Image.DecompressionBombError as exc:
        raise ValidationError(_TOO_LARGE) from exc
    except Exception as exc:  # Pillow raises many error types for malformed files.
        raise ValidationError(_NOT_AN_IMAGE) from exc
    if image.format != expected_format:
        raise ValidationError(_NOT_AN_IMAGE)
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise ValidationError(_TOO_LARGE)
    if getattr(image, "n_frames", 1) > 1:
        raise ValidationError("Animated images are not supported. Upload a single still image.")
    try:
        image.load()
        return ImageOps.exif_transpose(image)
    except Exception as exc:  # Truncated or corrupt pixel data.
        raise ValidationError(_NOT_AN_IMAGE) from exc


def _scaled(image: Image.Image, kind: str) -> Image.Image:
    """Shrink an image to its kind's limit without ever enlarging it.

    Args:
        image: The decoded image.
        kind: ``MediaAsset.Kind`` value deciding the limit.

    Returns:
        The image unchanged when it already fits, otherwise a resized copy.
    """
    width, height = image.size
    if kind == MediaAsset.Kind.ORG_LOGO:
        scale = min(1.0, LOGO_MAX_SIDE / max(width, height))
    else:
        scale = min(1.0, COVER_MAX_WIDTH / width)
    if scale >= 1.0:
        return image
    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def _encode(image: Image.Image, kind: str) -> EncodedImage:
    """Resize and re-encode a decoded image without any metadata.

    WebP keeps transparency, so it is the output format. PNG is used only when this Pillow build
    cannot write WebP.

    Args:
        image: The decoded image.
        kind: ``MediaAsset.Kind`` value deciding the size limit.

    Returns:
        The encoded bytes with their extension, content type and final dimensions.
    """
    has_alpha = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
    pixels = _scaled(image.convert("RGBA" if has_alpha else "RGB"), kind)
    # Emptying info removes exif, xmp, icc and text chunks: save() only writes what it is given.
    pixels.info = {}
    buffer = io.BytesIO()
    if features.check_module("webp"):
        pixels.save(buffer, format="WEBP", quality=WEBP_QUALITY, method=4)
        extension, content_type = "webp", "image/webp"
    else:
        pixels.save(buffer, format="PNG", optimize=True)
        extension, content_type = "png", "image/png"
    width, height = pixels.size
    return EncodedImage(buffer.getvalue(), extension, content_type, width, height)


def _clean_alt_text(kind: str, raw: str) -> str:
    """Normalise alt text and enforce that covers have a description.

    Args:
        kind: ``MediaAsset.Kind`` value of the upload.
        raw: The alt text as submitted.

    Returns:
        The alt text with whitespace collapsed. Empty for logos, which fall back to the club name.

    Raises:
        ValidationError: If the text is too long, or a cover has no description.
    """
    text = " ".join(raw.split())
    if len(text) > ALT_TEXT_MAX_LENGTH:
        raise ValidationError(f"Alt text must be {ALT_TEXT_MAX_LENGTH} characters or fewer.")
    if not text and kind == MediaAsset.Kind.ORG_COVER:
        raise ValidationError("Describe the cover image for people who use screen readers.")
    return text


def upload_media(
    actor: User,
    organization: Organization,
    *,
    kind: str,
    upload: UploadedFile,
    alt_text: str = "",
) -> MediaAsset:
    """Validate, re-encode and store an image for an organization.

    Args:
        actor: The user uploading; must be staff or an active officer of the organization.
        organization: The club the image is for.
        kind: ``MediaAsset.Kind.ORG_LOGO`` or ``MediaAsset.Kind.ORG_COVER``.
        upload: The uploaded file.
        alt_text: Description for screen readers.

    Returns:
        The saved MediaAsset, not yet attached to the organization.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the kind, file or alt text is not acceptable.
    """
    if kind not in MediaAsset.Kind.values:
        raise ValidationError("Choose a logo or a cover image.")
    if not can_manage_organization(actor, organization):
        raise PermissionDenied("You cannot change this club's images.")
    data = _read_bounded(upload)
    expected_format = _sniff_format(data)
    if expected_format is None:
        raise ValidationError(_NOT_AN_IMAGE)
    image = _decode(data, expected_format)
    alt = _clean_alt_text(kind, alt_text)
    encoded = _encode(image, kind)
    digest = hashlib.sha256(encoded.data).hexdigest()
    # Storage appends a random suffix when the name is taken, so each row owns its file.
    stored_name = default_storage.save(f"{digest}.{encoded.extension}", ContentFile(encoded.data))
    try:
        with transaction.atomic():
            asset = MediaAsset.objects.create(
                kind=kind,
                organization=organization,
                file=stored_name,
                content_type=encoded.content_type,
                width=encoded.width,
                height=encoded.height,
                bytes=len(encoded.data),
                sha256=digest,
                alt_text=alt,
                uploaded_by=actor,
            )
            record(
                "media.uploaded",
                asset,
                actor=actor,
                organization=organization,
                changes={
                    "kind": kind,
                    "bytes": len(encoded.data),
                    "width": encoded.width,
                    "height": encoded.height,
                    "sha256": digest,
                },
            )
    except Exception:
        default_storage.delete(stored_name)
        raise
    return asset


def _is_referenced(asset: MediaAsset) -> bool:
    """Check whether any organization still uses an asset as its logo or cover.

    Args:
        asset: The asset to check.

    Returns:
        True when an organization points at the asset.
    """
    in_organization = Organization.objects.filter(
        Q(logo_id=asset.pk) | Q(cover_id=asset.pk)
    ).exists()
    return in_organization or BadgeClass.objects.filter(image_id=asset.pk).exists()


def _is_expired(asset: MediaAsset, cutoff: datetime) -> bool:
    """Decide whether an unreferenced asset has been orphaned for long enough.

    Args:
        asset: The unreferenced asset.
        cutoff: Assets whose orphaning (or creation, when never used) is older than this expire.

    Returns:
        True when the asset may be deleted.
    """
    if asset.orphaned_at is not None:
        return asset.orphaned_at < cutoff
    return asset.created_at < cutoff


def _delete_file(name: str) -> None:
    """Delete a stored file, logging rather than raising when the backend fails.

    Args:
        name: Storage name of the file.
    """
    try:
        default_storage.delete(name)
    except OSError:
        logger.warning("Could not delete media file %s", name, exc_info=True)


def _purge_one(pk: uuid.UUID, cutoff: datetime) -> int:
    """Delete one expired, unreferenced asset and its file, after re-checking under a lock.

    The file is kept when another row still names it. Two rows can share a name when the storage
    overwrites an existing key, and deleting the file would break the other row.

    Args:
        pk: Primary key of the candidate asset.
        cutoff: Expiry cutoff passed to ``_is_expired``.

    Returns:
        1 when the asset was deleted, otherwise 0.
    """
    with transaction.atomic():
        asset = MediaAsset.objects.select_for_update().filter(pk=pk).first()
        if asset is None or not _is_expired(asset, cutoff) or _is_referenced(asset):
            return 0
        name = str(asset.file.name)
        asset.delete()
        if not MediaAsset.objects.filter(file=name).exists():
            transaction.on_commit(lambda: _delete_file(name))
    return 1


def purge_unreferenced_media(*, now: datetime, dry_run: bool = False) -> int:
    """Delete assets that no organization or badge uses and that have been orphaned for 30 days.

    An asset that was never attached expires 30 days after upload. Each candidate is locked and
    checked again before deletion, so an attach that wins the race keeps its asset.

    Args:
        now: The reference time.
        dry_run: When True, only count the candidates.

    Returns:
        The number of assets deleted, or the number that would be deleted.
    """
    cutoff = now - ORPHAN_RETENTION
    candidates = (
        MediaAsset.objects.filter(
            Q(orphaned_at__lt=cutoff) | Q(orphaned_at__isnull=True, created_at__lt=cutoff)
        )
        .filter(
            ~Exists(
                Organization.objects.filter(Q(logo_id=OuterRef("pk")) | Q(cover_id=OuterRef("pk")))
            )
        )
        .filter(~Exists(BadgeClass.objects.filter(image_id=OuterRef("pk"))))
    )
    if dry_run:
        return candidates.count()
    purged = 0
    last_pk: uuid.UUID | None = None
    while True:
        page = candidates.order_by("pk")
        if last_pk is not None:
            page = page.filter(pk__gt=last_pk)
        pks = list(page.values_list("pk", flat=True)[:GC_BATCH_SIZE])
        if not pks:
            break
        last_pk = pks[-1]
        purged += sum(_purge_one(pk, cutoff) for pk in pks)
    return purged
