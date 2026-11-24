"""Base protocol and data transfer objects for LMS connector adapters."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from engage.lti.models import LTIContext


class Capability(StrEnum):
    """Capabilities supported by LMS connector adapters."""

    COURSE_CATALOGUE = "course_catalogue"
    ENROLLMENTS = "enrollments"
    COURSE_STAFF = "course_staff"
    GROUPS = "groups"
    USER_IDS_IN_ROSTER = "user_ids_in_roster"
    SITE_GROUPS = "site_groups"
    LTI_SUBJECT_IS_USER_ID = "lti_subject_is_user_id"


@dataclass(frozen=True)
class RemoteCourse:
    """Mirrored LMS course summary.

    Attributes:
        external_id: Opaque LMS course identifier.
        title: Human-readable course title.
        short_code: Short code or course number.
        starts_at: Course start timestamp, or None if unscheduled.
        ends_at: Course end timestamp, or None if unscheduled.
    """

    external_id: str
    title: str
    short_code: str
    starts_at: datetime | None
    ends_at: datetime | None


@dataclass(frozen=True)
class RemoteMember:
    """Mirrored member identity from LMS roster or group.

    Attributes:
        username: LMS username.
        external_user_id: Upstream external user ID, or None if unresolved.
    """

    username: str
    external_user_id: str | None = None


@dataclass(frozen=True)
class RemoteEnrollment:
    """Mirrored course enrollment record.

    Attributes:
        member: Remote member identity.
        role: Course role, either learner or teaching_staff.
        is_active: Whether enrollment is currently active.
    """

    member: RemoteMember
    role: Literal["learner", "teaching_staff"]
    is_active: bool


@dataclass(frozen=True)
class RemoteGroup:
    """Mirrored course group (e.g. cohort, team, section).

    Attributes:
        kind: Group kind (cohort, team, section).
        external_id: Upstream group identifier.
        name: Upstream group name.
        members: Tuple of group member records.
    """

    kind: str
    external_id: str
    name: str
    members: tuple[RemoteMember, ...]


@dataclass(frozen=True)
class RemoteSiteGroup:
    """Mirrored site-level group (for example a Moodle cohort), not tied to one course.

    Attributes:
        external_id: Upstream group identifier.
        name: Upstream group name.
        members: Group members; empty unless the caller asked for members of this group.
    """

    external_id: str
    name: str
    members: tuple[RemoteMember, ...] = ()


class SiteGroupAdapter(Protocol):
    """Optional protocol for adapters declaring Capability.SITE_GROUPS."""

    def iter_site_groups(self) -> Iterator[RemoteSiteGroup]:
        """Iterate over all site groups, without members.

        Returns:
            Iterator of RemoteSiteGroup records with empty member tuples.
        """
        ...

    def get_site_group_members(
        self, external_ids: Sequence[str]
    ) -> dict[str, tuple[RemoteMember, ...]]:
        """Fetch members of the given site groups.

        Args:
            external_ids: Upstream group identifiers.

        Returns:
            Mapping of group identifier to its members.
        """
        ...


class ConnectorAdapter(Protocol):
    """Protocol defining the operations supported by an LMS connector adapter."""

    def capabilities(self) -> frozenset[Capability]:
        """Return the capabilities supported by this adapter.

        Returns:
            Frozenset of Capability values.
        """
        ...

    def external_course_id_for(self, context: LTIContext) -> str | None:
        """Return the upstream course external ID for an LTI launch context, if resolvable.

        Args:
            context: LTI context from a launch.

        Returns:
            Course ``external_id`` string for this connector, or ``None`` if unavailable.
        """
        ...

    def get_course(self, external_id: str) -> RemoteCourse | None:
        """Fetch course metadata from upstream LMS.

        Args:
            external_id: Opaque LMS course identifier.

        Returns:
            RemoteCourse record, or None if course is missing/deleted upstream.
        """
        ...

    def iter_courses(self) -> Iterator[RemoteCourse]:
        """Iterate over all available courses from upstream catalogue.

        Returns:
            Iterator of RemoteCourse records.
        """
        ...

    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]:
        """Iterate over all enrollments (learners and teaching staff) for a course.

        Args:
            course_external_id: Opaque LMS course identifier.

        Returns:
            Iterator of RemoteEnrollment records.
        """
        ...

    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]:
        """Iterate over all groups (cohorts, teams, sections) for a course.

        Args:
            course_external_id: Opaque LMS course identifier.

        Returns:
            Iterator of RemoteGroup records.
        """
        ...

    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]:
        """Resolve LMS usernames to upstream external user IDs.

        Args:
            usernames: Sequence of LMS username strings.

        Returns:
            Mapping of username to external user ID string.
        """
        ...

    def check(self) -> list[str]:
        """Verify upstream credentials and connectivity.

        Returns:
            List of warning or error strings, empty if healthy.
        """
        ...
