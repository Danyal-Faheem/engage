"""How each Engage model belongs to an institution.

One installation serves one institution, but every row still has to have an owner that can be named
without guessing. ``TENANCY`` holds one entry for each model, and
``test_tenancy_classification.py`` compares the entries with the models. A new model needs an entry
here.

Classes:

- ``root``: belongs to the institution directly. Other models reach the institution through it.
- ``identity``: the account model, and only that one.
- ``chain``: belongs to the institution of its parent. ``path`` lists the foreign keys to follow,
  such as ``registration.event.organization``. Every key on the path must be required, because a
  row with an empty key would have no owner.
- ``user``: belongs to the institution of one person. ``path`` names the required foreign key to
  that person.
- ``history``: a table that keeps old versions of another model. ``path`` is the label of that
  model.
- ``install``: shared by the whole installation on purpose, such as a lock table. It never holds
  personal data.
- ``review``: has no required owner today. This class is closed: a new model must use another one.
  Make a foreign key required, or make the model a ``root``.

A model that could follow two paths names the main one. The other is in a comment, and both must
lead to the same institution.
"""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from typing import Literal

TenancyClass = Literal["root", "identity", "chain", "user", "history", "install", "review"]


@dataclass(frozen=True)
class Tenancy:
    """The tenancy facts of one model.

    Attributes:
        kind: The tenancy class. The module docstring explains each one.
        path: The foreign keys to follow for ``chain`` and ``user``, or the original model for
            ``history``. Empty for the other classes.
        personal_data: Whether a row describes a person, or holds what they wrote or did. A link to
            whoever created or handled the row is not enough. A model that sets this must be
            covered by the data export and by account erasure (``engage/accounts/privacy.py``).
        install_unique: Unique rules that hold across the whole installation but should hold inside
            one institution. Use the constraint name, or the field name for ``unique=True``.
        opaque_unique: Unique rules on random or hashed values. They can stay installation-wide,
            because two institutions never pick the same value.
    """

    kind: TenancyClass
    path: str = ""
    _: KW_ONLY
    personal_data: bool
    install_unique: tuple[str, ...] = ()
    opaque_unique: tuple[str, ...] = ()


TENANCY: dict[str, Tenancy] = {
    "accounts.User": Tenancy("identity", personal_data=True, install_unique=("email",)),
    "accounts.ErasureRequest": Tenancy("user", "user", personal_data=True),
    "identity.LoginProvider": Tenancy(
        "root",
        personal_data=False,
        install_unique=(
            "identity_login_provider_lms_unique",
            "identity_login_provider_oidc_unique",
        ),
    ),
    "identity.ProviderAccount": Tenancy("chain", "provider", personal_data=True),
    "identity.OAuthAttempt": Tenancy(
        "chain", "provider", personal_data=True, opaque_unique=("state_hash",)
    ),
    "identity.SAMLProviderConfig": Tenancy("chain", "provider", personal_data=False),
    "identity.SAMLAttempt": Tenancy(
        "chain",
        "provider",
        personal_data=True,
        opaque_unique=("relay_state_hash", "identity_saml_attempt_completion_token_unique"),
    ),
    "identity.SAMLReplay": Tenancy("chain", "provider", personal_data=False),
    "lti.LTIRegistration": Tenancy(
        "root", personal_data=False, install_unique=("lti_registration_issuer_client_unique",)
    ),
    # Only the staff member who made the invite is required, and they do not own it.
    "lti.RegistrationInvite": Tenancy("review", personal_data=False, opaque_unique=("token_hash",)),
    "lti.LTIDeployment": Tenancy("chain", "registration", personal_data=False),
    "lti.LTIIdentity": Tenancy("chain", "registration", personal_data=True),
    "lti.LTIContext": Tenancy("chain", "deployment.registration", personal_data=False),
    "lti.OIDCLoginAttempt": Tenancy(
        "chain", "registration", personal_data=False, opaque_unique=("state_hash",)
    ),
    "lti.LaunchGrant": Tenancy("chain", "registration", personal_data=True),
    "lti.PendingLaunch": Tenancy(
        "chain", "registration", personal_data=True, opaque_unique=("token_hash",)
    ),
    "lti.ToolKey": Tenancy(
        "root",
        personal_data=False,
        install_unique=("lti_tool_key_single_active",),
        opaque_unique=("kid",),
    ),
    "lti.DeepLinkSession": Tenancy(
        "chain", "registration", personal_data=True, opaque_unique=("token_hash",)
    ),
    "lti.ConnectAssertion": Tenancy("chain", "registration", personal_data=False),
    # Also through context.deployment.registration.
    "lti.EventLineItem": Tenancy("chain", "event.organization", personal_data=False),
    "lti.AgsScoreJob": Tenancy("chain", "line_item.event.organization", personal_data=True),
    "organizations.Organization": Tenancy("root", personal_data=False, install_unique=("slug",)),
    "organizations.Membership": Tenancy("chain", "organization", personal_data=True),
    # Also through context.deployment.registration.
    "organizations.ContextOrganization": Tenancy("chain", "organization", personal_data=False),
    "organizations.Announcement": Tenancy("chain", "organization", personal_data=True),
    "organizations.Follow": Tenancy("chain", "organization", personal_data=True),
    # Not a database rule: ``Term.clean`` also refuses dates that overlap any other term.
    "organizations.Term": Tenancy("root", personal_data=False, install_unique=("name",)),
    "organizations.OfficerPosition": Tenancy("chain", "organization", personal_data=False),
    "organizations.RecordShare": Tenancy(
        "user", "user", personal_data=True, opaque_unique=("token_hash",)
    ),
    "organizations.OfficerTermRecord": Tenancy("chain", "organization", personal_data=True),
    # The club does not exist yet, and the applicant's link is cleared by erasure.
    "organizations.OrganizationApplication": Tenancy(
        "review",
        personal_data=True,
        install_unique=("organizations_app_open_name_uniq", "organizations_app_open_slug_uniq"),
    ),
    "organizations.ApplicationFounder": Tenancy("chain", "application", personal_data=True),
    # Also through term.
    "organizations.OrganizationRenewal": Tenancy("chain", "organization", personal_data=True),
    # The batch can name a login provider or an LTI registration, but only a people file does.
    "imports.ImportBatch": Tenancy("root", personal_data=False),
    "imports.ImportUpload": Tenancy("chain", "batch", personal_data=True),
    "imports.ImportRow": Tenancy("chain", "batch", personal_data=True),
    # The key names a row in the campus's old system, so two institutions can have the same one.
    "imports.ImportedRecord": Tenancy(
        "root", personal_data=False, install_unique=("imported_record_source_uniq",)
    ),
    "imports.ImportedPerson": Tenancy(
        "root", personal_data=True, install_unique=("imported_person_source_uniq",)
    ),
    "imports.ImportedSeat": Tenancy("chain", "membership.organization", personal_data=True),
    # The hash covers the platform or the login provider, so two institutions never share one.
    "imports.ErasedImportKey": Tenancy("root", personal_data=True, opaque_unique=("key_hash",)),
    "events.Event": Tenancy("chain", "organization", personal_data=False),
    "events.EventSeries": Tenancy("chain", "organization", personal_data=False),
    "events.EventReview": Tenancy("chain", "event.organization", personal_data=False),
    # Also through organization, which is the co-host.
    "events.EventHost": Tenancy("chain", "event.organization", personal_data=False),
    "events.Registration": Tenancy("chain", "event.organization", personal_data=True),
    "events.Attendance": Tenancy("chain", "registration.event.organization", personal_data=True),
    "events.CheckInAttempt": Tenancy("chain", "event.organization", personal_data=True),
    # Also through context.deployment.registration.
    "events.ContextEvent": Tenancy("chain", "event.organization", personal_data=False),
    "events.CalendarFeedToken": Tenancy(
        "user", "user", personal_data=True, opaque_unique=("token_hash",)
    ),
    "events.EventInterest": Tenancy("chain", "event.organization", personal_data=True),
    "events.EventQuestion": Tenancy("chain", "event.organization", personal_data=False),
    "events.RegistrationAnswer": Tenancy(
        "chain", "registration.event.organization", personal_data=True
    ),
    "feedback.EventFeedback": Tenancy("chain", "event.organization", personal_data=True),
    # Its login provider and its LTI registration are both optional.
    "connectors.Connector": Tenancy(
        "review", personal_data=False, install_unique=("connectors_connector_kind_base_url_uniq",)
    ),
    "connectors.Course": Tenancy("chain", "connector", personal_data=False),
    "connectors.CourseGroup": Tenancy("chain", "course.connector", personal_data=False),
    "connectors.SiteGroup": Tenancy("chain", "connector", personal_data=False),
    "connectors.ExternalUser": Tenancy("chain", "connector", personal_data=True),
    # Also through external_user.connector.
    "connectors.Enrollment": Tenancy("chain", "course.connector", personal_data=True),
    "connectors.CourseGroupMembership": Tenancy(
        "chain", "group.course.connector", personal_data=True
    ),
    # Also through external_user.connector.
    "connectors.SiteGroupMembership": Tenancy("chain", "site_group.connector", personal_data=True),
    # Reaches a connector only through its list of courses, which can be empty.
    "connectors.Program": Tenancy("review", personal_data=False),
    "connectors.SyncJob": Tenancy("chain", "connector", personal_data=False),
    "health.HealthCheckRun": Tenancy("root", personal_data=False),
    # Its note is free text of staff, which can name a person.
    "health.SetupAcknowledgement": Tenancy("root", personal_data=True, install_unique=("key",)),
    "jobs.Job": Tenancy("root", personal_data=True, install_unique=("jobs_job_dedupe_key_uniq",)),
    # Its recipient's account is optional.
    "notifications.OutboundEmail": Tenancy(
        "review",
        personal_data=True,
        install_unique=("notifications_outboundemail_dedupe_key_uniq",),
    ),
    "notifications.Notification": Tenancy("user", "user", personal_data=True),
    "notifications.NotificationPreference": Tenancy("user", "user", personal_data=True),
    "notifications.PushSubscription": Tenancy(
        "user", "user", personal_data=True, opaque_unique=("endpoint",)
    ),
    "notifications.ReminderDispatch": Tenancy(
        "chain", "registration.event.organization", personal_data=True
    ),
    # A system event can have neither an actor nor an organization.
    "audit.AuditEvent": Tenancy("review", personal_data=True),
    # The reported item is a plain id, not a foreign key.
    "moderation.ContentReport": Tenancy("review", personal_data=True),
    "reports.CampusDailyStats": Tenancy("root", personal_data=False, install_unique=("date",)),
    "reports.OrgDailyStats": Tenancy("chain", "organization", personal_data=False),
    "media.MediaAsset": Tenancy("chain", "organization", personal_data=False),
    # A campus badge has no issuing club.
    "badges.BadgeClass": Tenancy("review", personal_data=False),
    "badges.BadgeAward": Tenancy("chain", "badge", personal_data=True),
    "badges.BadgeEvaluationRun": Tenancy("root", personal_data=False, install_unique=("day",)),
    "integrations.ApiToken": Tenancy("root", personal_data=False, opaque_unique=("token_hash",)),
    "integrations.WebhookEndpoint": Tenancy("root", personal_data=False),
}

# The models that existed before any model had an ``institution`` foreign key. Fill this in with
# the change that adds the first one. Every model added after that needs its own.
MODELS_BEFORE_INSTITUTION: frozenset[str] = frozenset()
