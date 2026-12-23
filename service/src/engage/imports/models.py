"""Database models for file imports: the batch, its working data, and where imported rows went."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class ImportKind(models.TextChoices):
    """What the rows of an import file describe."""

    CLUBS = "clubs", "Clubs"
    PEOPLE = "people", "People"
    MEMBERSHIPS = "memberships", "Memberships and officers"
    EVENTS = "events", "Past events"
    ATTENDANCE = "attendance", "Attendance"


class ImportBatch(models.Model):
    """One uploaded file and how far its import has got.

    The working data (the file, its rows, ``headers`` and ``mapping``) is purged. The batch itself
    stays as the record of who imported what.
    """

    class Status(models.TextChoices):
        """How far the import has got."""

        READING = "reading", "Reading the file"
        UPLOADED = "uploaded", "Waiting for the columns"
        VALIDATING = "validating", "Checking the rows"
        VALIDATED = "validated", "Ready to import"
        APPLYING = "applying", "Importing"
        APPLIED = "applied", "Imported"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    class FileFormat(models.TextChoices):
        """The file formats that can be read."""

        CSV = "csv", "CSV"
        XLSX = "xlsx", "XLSX"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=16, choices=ImportKind.choices)
    # Source ids are unique inside one source, so a second file from it updates the same rows.
    source_key = models.SlugField(max_length=64)
    source_label = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.READING)
    # Counts the jobs of this batch. A job whose number is no longer current stops.
    attempt = models.PositiveSmallIntegerField(default=1)
    login_provider = models.ForeignKey(
        "identity.LoginProvider",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="import_batches",
    )
    lti_registration = models.ForeignKey(
        "lti.LTIRegistration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="import_batches",
    )
    original_filename = models.CharField(max_length=255)
    file_format = models.CharField(max_length=8, choices=FileFormat.choices)
    file_sha256 = models.CharField(max_length=64)
    headers = models.JSONField(default=list, blank=True)
    # Column name to field. The field is empty for a column that staff left out.
    mapping = models.JSONField(default=dict, blank=True)
    # Rows by action, and among them the officer seats and the rows with a remark. ``written`` is
    # how many rows the import has created, updated or connected to an account so far. That stays
    # when it fails or is cancelled.
    counts = models.JSONField(default=dict, blank=True)
    # Written for staff. It never repeats a value from the file.
    error_message = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="import_batches_created",
    )
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="import_batches_applied",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    validated_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "id")
        verbose_name_plural = "import batches"
        indexes = [models.Index(fields=("status", "created_at"), name="import_batch_status_idx")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(kind=ImportKind.PEOPLE)
                    & (
                        Q(login_provider__isnull=False, lti_registration__isnull=True)
                        | Q(login_provider__isnull=True, lti_registration__isnull=False)
                    )
                )
                | (
                    ~Q(kind=ImportKind.PEOPLE)
                    & Q(login_provider__isnull=True, lti_registration__isnull=True)
                ),
                name="import_batch_binding",
            )
        ]

    def __str__(self) -> str:
        """Return the kind, source and status."""
        return f"{self.kind} from {self.source_key} ({self.status})"


class ImportUpload(models.Model):
    """The uploaded file, kept apart so that listing batches never loads it.

    The file names people, so it stays in the database. Media storage can be publicly readable.
    """

    batch = models.OneToOneField(
        ImportBatch, on_delete=models.CASCADE, primary_key=True, related_name="upload"
    )
    content = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        """Return the batch this file belongs to."""
        return f"File of import {self.batch_id}"


class ImportRow(models.Model):
    """One row of a file as staff review it, and what happened to it."""

    class Action(models.TextChoices):
        """What the import will do, or did, with a row."""

        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        UNCHANGED = "unchanged", "No change"
        SKIP = "skip", "Skip"
        ERROR = "error", "Error"

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="rows")
    # The row number in the file, so staff can find the row. The header is row 1.
    row_number = models.PositiveIntegerField()
    source_id = models.CharField(max_length=255, blank=True)
    # The person a row is about, for the kinds that name one. Erasure finds rows by it.
    person_source_id = models.CharField(max_length=255, blank=True, db_index=True)
    # The mapped columns only. An event also has the time zone that its times were read in.
    values = models.JSONField(default=dict)
    action = models.CharField(max_length=16, choices=Action.choices)
    # A list of {"field", "code", "message"}.
    errors = models.JSONField(default=list, blank=True)
    # The fields that an update changes, by name.
    changed = models.JSONField(default=list, blank=True)
    # "app.Model:<pk>" of the record the row created or matched.
    target_ref = models.CharField(max_length=80, blank=True)
    # Set once the row is finished, whatever its action. A resumed job takes the rows without it.
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("batch", "row_number")
        indexes = [models.Index(fields=("batch", "action"), name="import_row_action_idx")]
        constraints = [
            models.UniqueConstraint(fields=("batch", "row_number"), name="import_row_number_uniq")
        ]

    def __str__(self) -> str:
        """Return the row number and action, never a value from the file."""
        return f"Row {self.row_number} ({self.action})"


class ImportedRecord(models.Model):
    """Which club or event a source id became, and the values the last import wrote.

    A later import changes a field only while the live value still equals the stored one, so an
    officer's edit is never undone.
    """

    source_key = models.CharField(max_length=64)
    kind = models.CharField(max_length=16, choices=ImportKind.choices)
    source_id = models.CharField(max_length=255)
    target_model = models.CharField(max_length=64)
    target_pk = models.CharField(max_length=64)
    imported_values = models.JSONField(default=dict)
    first_batch = models.ForeignKey(
        ImportBatch, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    last_batch = models.ForeignKey(
        ImportBatch, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=("target_model", "target_pk"), name="imported_record_target_idx")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("source_key", "kind", "source_id"), name="imported_record_source_uniq"
            )
        ]

    def __str__(self) -> str:
        """Return the kind, source and target."""
        return f"{self.kind} from {self.source_key}: {self.target_model}:{self.target_pk}"


class ImportedPerson(models.Model):
    """Which sign-in identity a person in the other system has.

    There is no link to the account. It is looked up through the identity each time, so a row can
    never point to an account that has since been merged into another one.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_key = models.CharField(max_length=64)
    source_id = models.CharField(max_length=255)
    login_provider = models.ForeignKey(
        "identity.LoginProvider",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="imported_people",
    )
    lti_registration = models.ForeignKey(
        "lti.LTIRegistration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="imported_people",
    )
    subject = models.CharField(max_length=512)
    first_batch = models.ForeignKey(
        ImportBatch, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    last_batch = models.ForeignKey(
        ImportBatch, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    last_imported_at = models.DateTimeField()

    class Meta:
        verbose_name_plural = "imported people"
        indexes = [
            models.Index(fields=("login_provider", "subject"), name="imported_person_provider_idx"),
            models.Index(fields=("lti_registration", "subject"), name="imported_person_lti_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("source_key", "source_id"), name="imported_person_source_uniq"
            ),
            models.UniqueConstraint(
                fields=("source_key", "login_provider", "subject"),
                condition=Q(login_provider__isnull=False),
                name="imported_person_provider_uniq",
            ),
            models.UniqueConstraint(
                fields=("source_key", "lti_registration", "subject"),
                condition=Q(lti_registration__isnull=False),
                name="imported_person_lti_uniq",
            ),
            models.CheckConstraint(
                condition=Q(login_provider__isnull=False, lti_registration__isnull=True)
                | Q(login_provider__isnull=True, lti_registration__isnull=False),
                name="imported_person_binding",
            ),
        ]

    def __str__(self) -> str:
        """Return the row id, never the person's identifier."""
        return f"Imported person {self.id}"


class ImportedSeat(models.Model):
    """An officer seat from a file. It gives no rights until a staff member approves it."""

    class Outcome(models.TextChoices):
        """What staff decided about the seat."""

        PENDING = "pending", "Waiting for staff"
        APPOINTED = "appointed", "Appointed"
        DECLINED = "declined", "Declined"
        SKIPPED = "skipped", "Skipped"

    membership = models.OneToOneField(
        "organizations.Membership", on_delete=models.CASCADE, related_name="imported_seat"
    )
    # What staff called the other system in this import.
    source_label = models.CharField(max_length=200)
    officer_title = models.CharField(max_length=120)
    position = models.ForeignKey(
        "organizations.OfficerPosition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    term = models.ForeignKey(
        "organizations.Term", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    ends_on = models.DateField(null=True, blank=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices, default=Outcome.PENDING)
    skip_reason = models.CharField(max_length=200, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="imported_seats_decided",
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        """Return the seat's outcome."""
        return f"Imported seat on membership {self.membership_id} ({self.outcome})"


class ErasedImportKey(models.Model):
    """A sign-in identity whose account was erased, so that an import does not make it again.

    Only a keyed hash is stored. It is kept without an end date, for this purpose only.
    """

    key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        """Return the row id, never the hash."""
        return f"Erased identity {self.pk}"
