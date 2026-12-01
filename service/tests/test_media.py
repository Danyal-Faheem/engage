from __future__ import annotations

import io
import struct
import zlib
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.media.models import MediaAsset
from engage.media.services import (
    MAX_UPLOAD_BYTES,
    ORPHAN_RETENTION,
    purge_unreferenced_media,
    upload_media,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    update_organization,
)

pytestmark = pytest.mark.django_db


# --- helpers -----------------------------------------------------------------------------------


def _png(size: tuple[int, int] = (40, 30), *, alpha: bool = False) -> bytes:
    """Return a small PNG, optionally with a transparent pixel."""
    mode = "RGBA" if alpha else "RGB"
    color: Any = (200, 30, 30, 255) if alpha else (200, 30, 30)
    image = Image.new(mode, size, color)
    if alpha:
        image.putpixel((0, 0), (0, 0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _jpeg_with_exif(artist: str) -> bytes:
    """Return a JPEG whose EXIF block names an artist, to prove metadata is removed."""
    exif = Image.Exif()
    exif[0x013B] = artist  # Artist
    exif[0x0131] = "Camera Vendor Software"  # Software
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 200)).save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def _png_header_only(width: int, height: int) -> bytes:
    """Return a PNG whose IHDR claims a huge size while its pixel data is a few bytes."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\x00" * 3))
        + chunk(b"IEND", b"")
    )


def _upload(data: bytes, name: str = "logo.png") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="application/octet-stream")


def _decoded(data: bytes) -> Image.Image:
    """Open stored output bytes, as a reader would."""
    return Image.open(io.BytesIO(data))


@pytest.fixture
def media_root(settings: Any, tmp_path: Path) -> Path:
    """Store uploads in a temporary directory instead of the checkout."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def staff(db: None) -> User:
    return User.objects.create_user(email="media-staff@example.edu", is_staff=True)


@pytest.fixture
def officer(db: None) -> User:
    return User.objects.create_user(email="media-officer@example.edu", display_name="Olive")


@pytest.fixture
def member(db: None) -> User:
    return User.objects.create_user(email="media-member@example.edu")


@pytest.fixture
def learner(db: None) -> User:
    return User.objects.create_user(email="media-learner@example.edu")


@pytest.fixture
def club(staff: User, officer: User, member: User) -> Organization:
    org = create_organization(staff, slug="robotics", name="Robotics Club")
    create_membership_for_staff(staff, org, officer, role=Membership.Role.OFFICER)
    create_membership_for_staff(staff, org, member)
    return org


@pytest.fixture
def other_club(staff: User) -> Organization:
    return create_organization(staff, slug="chess", name="Chess Club")


def _store(actor: User, org: Organization, kind: str = "org_logo", alt: str = "") -> MediaAsset:
    if kind == MediaAsset.Kind.ORG_COVER and not alt:
        alt = "A wide photo of the robotics lab"
    return upload_media(
        actor,
        org,
        kind=kind,
        upload=_upload(_png((800, 400)), name="x.png"),
        alt_text=alt,
    )


# --- image processing: malicious and malformed input ------------------------------------------


@pytest.mark.parametrize(
    ("label", "data"),
    [
        ("svg with script", b'<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>'),
        ("html page", b"<!doctype html><html><script>alert(1)</script></html>"),
        ("plain text", b"not an image at all"),
        ("empty file", b""),
        ("truncated png", _png()[:-40]),
        ("png header with a 20000 by 20000 claim", _png_header_only(20000, 20000)),
        ("png claiming 5000 by 5000", _png_header_only(5000, 5000)),
    ],
)
def test_malformed_uploads_are_rejected_without_a_500(
    label: str, data: bytes, staff: User, club: Organization, media_root: Path
) -> None:
    with pytest.raises(ValidationError):
        upload_media(staff, club, kind="org_logo", upload=_upload(data))
    assert not MediaAsset.objects.exists(), label


def test_svg_with_a_png_name_and_png_with_an_svg_name(
    staff: User, club: Organization, media_root: Path
) -> None:
    # The file name is never trusted: the bytes decide the format.
    asset = upload_media(staff, club, kind="org_logo", upload=_upload(_png(), name="logo.svg"))
    assert asset.content_type == "image/webp"
    with pytest.raises(ValidationError):
        upload_media(
            staff,
            club,
            kind="org_logo",
            upload=_upload(b"<svg><script>1</script></svg>", name="logo.png"),
        )


def test_polyglot_jpeg_with_appended_script_keeps_only_pixels(
    staff: User, club: Organization, media_root: Path
) -> None:
    polyglot = _jpeg_with_exif("someone") + b"<script>alert('stored xss')</script>"
    asset = upload_media(staff, club, kind="org_logo", upload=_upload(polyglot, name="a.jpg"))
    stored = default_storage.open(asset.file.name, "rb").read()
    assert b"<script" not in stored
    assert b"stored xss" not in stored


def test_exif_and_other_metadata_are_stripped(
    staff: User, club: Organization, media_root: Path
) -> None:
    asset = upload_media(
        staff,
        club,
        kind="org_logo",
        upload=_upload(_jpeg_with_exif("Private Person"), name="photo.jpg"),
    )
    stored = default_storage.open(asset.file.name, "rb").read()
    assert b"Private Person" not in stored
    assert b"Camera Vendor" not in stored
    reopened = _decoded(stored)
    assert len(reopened.getexif()) == 0
    assert "exif" not in reopened.info
    assert "icc_profile" not in reopened.info
    assert "xmp" not in reopened.info


def test_animated_gif_and_webp_are_refused(
    staff: User, club: Organization, media_root: Path
) -> None:
    frames = [Image.new("RGB", (8, 8), (255, 0, 0)), Image.new("RGB", (8, 8), (0, 255, 0))]
    gif = io.BytesIO()
    frames[0].save(gif, format="GIF", save_all=True, append_images=frames[1:])
    webp = io.BytesIO()
    frames[0].save(webp, format="WEBP", save_all=True, append_images=frames[1:])
    for data in (gif.getvalue(), webp.getvalue()):
        with pytest.raises(ValidationError, match="Animated images"):
            upload_media(staff, club, kind="org_logo", upload=_upload(data))
    assert not MediaAsset.objects.exists()


def test_oversized_upload_is_refused_before_decoding(
    staff: User, club: Organization, media_root: Path
) -> None:
    data = _png() + b"\0" * (MAX_UPLOAD_BYTES + 1)
    with pytest.raises(ValidationError, match="5 MB"):
        upload_media(staff, club, kind="org_logo", upload=_upload(data))


def test_logo_is_fitted_to_256_and_cover_to_1280_wide_without_enlarging(
    staff: User, club: Organization, media_root: Path
) -> None:
    logo = upload_media(
        staff, club, kind="org_logo", upload=_upload(_png((1000, 500)), name="l.png")
    )
    assert (logo.width, logo.height) == (256, 128)
    cover = upload_media(
        staff,
        club,
        kind="org_cover",
        upload=_upload(_png((2000, 1000)), name="c.png"),
        alt_text="Team photo",
    )
    assert (cover.width, cover.height) == (1280, 640)
    small = upload_media(staff, club, kind="org_logo", upload=_upload(_png((30, 20))))
    assert (small.width, small.height) == (30, 20)


def test_transparency_survives_and_output_is_content_addressed(
    staff: User, club: Organization, media_root: Path
) -> None:
    asset = upload_media(staff, club, kind="org_logo", upload=_upload(_png(alpha=True)))
    stored = default_storage.open(asset.file.name, "rb").read()
    assert _decoded(stored).mode == "RGBA"
    assert asset.content_type == "image/webp"
    assert asset.file.name.startswith(asset.sha256)
    assert asset.bytes == len(stored)


def test_alt_text_rules(staff: User, club: Organization, media_root: Path) -> None:
    with pytest.raises(ValidationError, match="Describe the cover"):
        upload_media(staff, club, kind="org_cover", upload=_upload(_png()), alt_text="  ")
    logo = upload_media(staff, club, kind="org_logo", upload=_upload(_png()), alt_text="  ")
    assert logo.alt_text == ""
    with pytest.raises(ValidationError, match="500 characters"):
        upload_media(staff, club, kind="org_logo", upload=_upload(_png()), alt_text="x" * 501)
    tidy = upload_media(
        staff, club, kind="org_logo", upload=_upload(_png()), alt_text=" Robot   mascot \n"
    )
    assert tidy.alt_text == "Robot mascot"


# --- permissions ------------------------------------------------------------------------------


def test_only_staff_and_active_officers_may_upload(
    staff: User, officer: User, member: User, learner: User, club: Organization, media_root: Path
) -> None:
    upload_media(officer, club, kind="org_logo", upload=_upload(_png()))
    upload_media(staff, club, kind="org_logo", upload=_upload(_png()))
    for outsider in (member, learner):
        with pytest.raises(PermissionDenied):
            upload_media(outsider, club, kind="org_logo", upload=_upload(_png()))


def test_a_club_cannot_take_another_clubs_image(
    officer: User, staff: User, club: Organization, other_club: Organization, media_root: Path
) -> None:
    create_membership_for_staff(staff, other_club, officer, role=Membership.Role.OFFICER)
    foreign = _store(officer, other_club)
    with pytest.raises(ValidationError, match="uploaded for this club"):
        update_organization(officer, club, logo_id=foreign.pk)


# --- attaching to a club: services and the PATCH endpoint --------------------------------------


def test_officer_attaches_and_removes_images_and_the_change_is_audited(
    officer: User, club: Organization, media_root: Path
) -> None:
    logo = _store(officer, club, "org_logo")
    cover = _store(officer, club, "org_cover")
    updated = update_organization(officer, club, logo_id=logo.pk, cover_id=cover.pk)
    assert updated.logo_id == logo.pk
    assert updated.cover_id == cover.pk
    assert updated.resolved_logo_url == logo.url
    assert updated.logo_alt_text == "Robotics Club"  # logo default alt text
    assert updated.cover_alt_text == "A wide photo of the robotics lab"

    replacement = _store(officer, club, "org_logo")
    update_organization(officer, club, logo_id=replacement.pk)
    logo.refresh_from_db()
    assert logo.orphaned_at is not None
    update_organization(officer, club, logo_id=None)
    updated.refresh_from_db()
    assert updated.logo_id is None
    replacement.refresh_from_db()
    assert replacement.orphaned_at is not None

    events = AuditEvent.objects.filter(action="organization.image_changed", object_id=str(club.pk))
    # attach logo, attach cover, replace logo, remove logo
    assert events.count() == 4


def test_wrong_kind_is_refused(officer: User, club: Organization, media_root: Path) -> None:
    cover = _store(officer, club, "org_cover")
    with pytest.raises(ValidationError):
        update_organization(officer, club, logo_id=cover.pk)


def test_serializer_prefers_the_asset_and_falls_back_to_the_url(
    officer: User, club: Organization, media_root: Path
) -> None:
    club.logo_url = "https://cdn.example.edu/old.png"
    club.save(update_fields=["logo_url"])
    club.refresh_from_db()
    assert club.resolved_logo_url == "https://cdn.example.edu/old.png"
    assert club.logo_alt_text == "Robotics Club"

    logo = _store(officer, club, "org_logo", alt="Gear emblem")
    update_organization(officer, club, logo_id=logo.pk)
    club.refresh_from_db()
    assert club.resolved_logo_url == logo.url
    assert club.logo_alt_text == "Gear emblem"


def test_patch_endpoint_attaches_and_removes_images(
    officer: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    logo = _store(officer, club, "org_logo")
    res = api.patch(f"/api/v1/organizations/{club.pk}/", {"logo_id": str(logo.pk)}, format="json")
    assert res.status_code == 200, res.content
    body = res.json()
    assert body["logo_url"] == logo.url
    assert body["logo_alt_text"] == "Robotics Club"
    assert body["cover_image_url"] == ""

    res = api.patch(f"/api/v1/organizations/{club.pk}/", {"logo_id": None}, format="json")
    assert res.status_code == 200
    assert res.json()["logo_url"] == ""


def test_patch_endpoint_rejects_an_unknown_image(
    officer: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    res = api.patch(
        f"/api/v1/organizations/{club.pk}/",
        {"logo_id": "00000000-0000-4000-8000-000000000001"},
        format="json",
    )
    assert res.status_code == 400
    assert "logo_id" in res.json()


def test_organization_lists_resolve_images_without_per_row_queries(
    staff: User, officer: User, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(staff)

    def make_club(index: int) -> None:
        org = create_organization(staff, slug=f"club-{index}", name=f"Club {index}")
        logo = _store(staff, org, "org_logo")
        update_organization(staff, org, logo_id=logo.pk)

    make_club(0)
    with CaptureQueriesContext(connection) as one:
        assert api.get("/api/v1/organizations/").status_code == 200
    for index in range(1, 6):
        make_club(index)
    with CaptureQueriesContext(connection) as six:
        res = api.get("/api/v1/organizations/")
    assert res.status_code == 200
    assert all(row["logo_url"].startswith("/media/") for row in res.json()["results"])
    assert len(six) == len(one)


# --- upload endpoint -------------------------------------------------------------------------


def _post_upload(api: APIClient, org: Organization | None, data: bytes, **extra: Any) -> Any:
    payload: dict[str, Any] = {
        "organization": str(org.pk) if org else "00000000-0000-4000-8000-000000000002",
        "kind": "org_logo",
        "file": _upload(data, name=extra.pop("name", "logo.png")),
    }
    payload.update(extra)
    return api.post("/api/v1/media/", payload, format="multipart")


def test_upload_endpoint_returns_the_stored_asset(
    officer: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    res = _post_upload(api, club, _png())
    assert res.status_code == 201, res.content
    body = res.json()
    assert body["kind"] == "org_logo"
    assert body["url"].startswith("/media/")
    assert body["content_type"] == "image/webp"
    assert "file" not in body


def test_upload_endpoint_permissions_and_validation(
    officer: User, member: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(member)
    assert _post_upload(api, club, _png()).status_code == 403
    api.force_authenticate(officer)
    assert _post_upload(api, None, _png()).status_code == 404
    res = _post_upload(api, club, b"<svg><script>1</script></svg>", name="logo.png")
    assert res.status_code == 400
    res = _post_upload(api, club, _png(), kind="org_banner")
    assert res.status_code == 400
    res = _post_upload(api, club, _png(), kind="org_cover")
    assert res.status_code == 400  # covers need alt text
    anonymous = APIClient()
    assert _post_upload(anonymous, club, _png()).status_code in (401, 403)


def test_upload_endpoint_refuses_declared_bodies_over_the_limit(
    officer: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    res = api.post(
        "/api/v1/media/",
        data=b"x",
        content_type="multipart/form-data; boundary=abc",
        CONTENT_LENGTH=str(MAX_UPLOAD_BYTES + 10 * 1024 * 1024),
    )
    assert res.status_code == 413


def test_upload_endpoint_is_rate_limited_per_client(
    officer: User, club: Organization, media_root: Path
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    statuses = [_post_upload(api, club, _png((4, 4))).status_code for _ in range(21)]
    assert statuses == [201] * 20 + [429]


# --- serving ----------------------------------------------------------------------------------


def test_media_files_are_served_with_hardening_headers(
    officer: User, club: Organization, media_root: Path
) -> None:
    logo = _store(officer, club, "org_logo")
    res = APIClient().get(logo.url)
    assert res.status_code == 200
    assert res["Content-Type"] == "image/webp"
    assert res["X-Content-Type-Options"] == "nosniff"
    assert res["Content-Disposition"] == "inline"
    assert "immutable" in res["Cache-Control"]
    assert "sandbox" in res["Content-Security-Policy"]
    assert b"".join(res.streaming_content)[:4] == b"RIFF"


@pytest.mark.parametrize(
    "path",
    [
        "/media/unknown-name.webp",
        "/media/..%2Fsecret.webp",
        "/media/" + "a" * 64 + ".svg",
        "/media/" + "0" * 64 + ".webp",
    ],
)
def test_unknown_or_malformed_media_names_are_404(path: str, media_root: Path) -> None:
    assert APIClient().get(path).status_code == 404


def test_media_path_never_falls_back_to_the_spa(media_root: Path) -> None:
    res = APIClient().get("/media/not-an-image")
    assert res.status_code == 404
    assert b"engage-theme" not in res.content


def test_media_refuses_writes(media_root: Path) -> None:
    assert APIClient().post("/media/" + "0" * 64 + ".webp").status_code == 405


# --- purging unreferenced media ---------------------------------------------------------------


def _backdate(asset: MediaAsset, days: int) -> None:
    MediaAsset.objects.filter(pk=asset.pk).update(created_at=timezone.now() - timedelta(days=days))


def test_purge_deletes_old_unused_assets_and_their_files(
    officer: User,
    club: Organization,
    media_root: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    used = _store(officer, club, "org_logo")
    unused = _store(officer, club, "org_cover")
    update_organization(officer, club, logo_id=used.pk)
    _backdate(used, 90)
    _backdate(unused, 40)
    file_path = Path(default_storage.path(unused.file.name))
    assert file_path.exists()

    assert purge_unreferenced_media(now=timezone.now(), dry_run=True) == 1
    assert MediaAsset.objects.filter(pk=unused.pk).exists()

    with django_capture_on_commit_callbacks(execute=True):
        assert purge_unreferenced_media(now=timezone.now()) == 1
    assert not MediaAsset.objects.filter(pk=unused.pk).exists()
    assert not file_path.exists()
    assert MediaAsset.objects.filter(pk=used.pk).exists()  # still referenced


def test_purge_keeps_a_file_that_another_row_still_names(
    officer: User,
    club: Organization,
    media_root: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Two rows can name one file, as with a storage that overwrites. Purging one keeps the file."""
    name = default_storage.save("shared-digest.png", ContentFile(_png((40, 30))))
    rows = [
        MediaAsset.objects.create(
            kind=MediaAsset.Kind.ORG_LOGO,
            organization=club,
            file=name,
            content_type="image/png",
            width=40,
            height=30,
            bytes=len(_png((40, 30))),
            sha256="0" * 64,
            uploaded_by=officer,
        )
        for _ in range(2)
    ]
    expired, fresh = rows
    _backdate(expired, 40)
    file_path = Path(default_storage.path(name))

    with django_capture_on_commit_callbacks(execute=True):
        assert purge_unreferenced_media(now=timezone.now()) == 1

    assert not MediaAsset.objects.filter(pk=expired.pk).exists()
    assert MediaAsset.objects.filter(pk=fresh.pk).exists()
    assert file_path.exists()


def test_recently_replaced_images_wait_thirty_days_after_replacement(
    officer: User, club: Organization, media_root: Path
) -> None:
    old = _store(officer, club, "org_logo")
    update_organization(officer, club, logo_id=old.pk)
    _backdate(old, 400)
    update_organization(officer, club, logo_id=None)
    assert purge_unreferenced_media(now=timezone.now()) == 0
    later = timezone.now() + ORPHAN_RETENTION + timedelta(days=1)
    assert purge_unreferenced_media(now=later) == 1


def test_purge_command_reports_media_rows(
    officer: User, club: Organization, media_root: Path
) -> None:
    stale = _store(officer, club, "org_logo")
    _backdate(stale, 31)
    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    assert "MediaAsset: 1 row(s) purged." in out.getvalue()
    assert not MediaAsset.objects.exists()


# --- personal data ----------------------------------------------------------------------------


def test_export_lists_uploads_and_erasure_keeps_the_asset_without_the_uploader(
    officer: User, club: Organization, media_root: Path
) -> None:
    asset = _store(officer, club, "org_logo")
    update_organization(officer, club, logo_id=asset.pk)

    uploads = export_user_data(officer)["acted_references"]["media_uploads"]
    assert [row["id"] for row in uploads] == [str(asset.pk)]
    assert "file" not in uploads[0]

    erase_user(officer)
    asset.refresh_from_db()
    assert asset.uploaded_by_id is None
    club.refresh_from_db()
    assert club.logo_id == asset.pk  # the club keeps its image
    assert Path(default_storage.path(asset.file.name)).exists()


# --- PostgreSQL row locks -----------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_attach_and_purge_of_the_same_asset_never_leave_a_dangling_logo(
    officer: User,
    club: Organization,
    media_root: Path,
    race: Callable[..., list[BaseException | None]],
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    asset = _store(officer, club, "org_logo")
    _backdate(asset, 60)
    pk = asset.pk

    outcomes = race(
        lambda: update_organization(officer, Organization.objects.get(pk=club.pk), logo_id=pk),
        lambda: purge_unreferenced_media(now=timezone.now()),
    )

    attach_error = outcomes[0]
    assert outcomes[1] is None
    if attach_error is not None:
        assert isinstance(attach_error, ValidationError)
    club.refresh_from_db()
    survived = MediaAsset.objects.filter(pk=pk).exists()
    if survived:
        assert club.logo_id == pk
    else:
        assert club.logo_id is None
        assert attach_error is not None
