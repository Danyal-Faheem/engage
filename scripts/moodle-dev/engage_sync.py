"""Mirror the demo course and cohort into Engage. Run through ``manage.py shell``.

Environment: ``MOODLE_BASE_URL``, ``DEV_COURSE_ID`` and ``DEV_COHORT_ID`` (Moodle ids from the
seed) and ``ENGAGE_CONNECTOR_MOODLE_TOKEN`` (read by the adapter, never printed). Idempotent.
"""

import os

from django.core.management import call_command

from engage.connectors.models import (
    Connector,
    Course,
    Enrollment,
    SiteGroup,
    SiteGroupMembership,
    SyncJob,
)

connector = Connector.objects.get(kind="moodle", base_url=os.environ["MOODLE_BASE_URL"])


def drain() -> None:
    """Queue a catalogue job (it also mirrors the cohorts) and run every queued job."""
    SyncJob.objects.create(connector=connector, reason=SyncJob.Reason.MANUAL)
    call_command("engage_sync", "--once")


call_command("engage_sync", "--connector", str(connector.id), "--discover")
drain()
course = Course.objects.get(connector=connector, external_id=os.environ["DEV_COURSE_ID"])
course.tracked = True
course.save(update_fields=["tracked"])
site_group = SiteGroup.objects.get(connector=connector, external_id=os.environ["DEV_COHORT_ID"])
site_group.tracked = True
site_group.save(update_fields=["tracked"])
drain()  # tracked cohort members
call_command("engage_sync", "--once")  # tracked course roster and groups

failed = list(SyncJob.objects.filter(connector=connector, status="failed"))
assert not failed, f"sync jobs failed: {[(job.error_code, job.reason) for job in failed]}"
roles = sorted(
    Enrollment.objects.filter(course=course, is_active=True).values_list("role", flat=True)
)
members = SiteGroupMembership.objects.filter(site_group=site_group).count()
print(f"synced course roles={roles} cohort_members={members}")
