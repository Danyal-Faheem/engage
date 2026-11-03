"""Sync the seeded Moodle site into Engage and assert the mirror. Run through ``manage.py shell``.

Environment: ``CONNECTOR_ID`` is the Engage connector UUID, ``ENGAGE_CONNECTOR_MOODLE_TOKEN`` the
web service token (read by the adapter, never printed), ``EXPECTED_COURSE_ID`` and
``EXPECTED_COHORT_ID`` the Moodle ids from the seed step.
"""

import os

from django.core.management import call_command

from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    SiteGroup,
    SiteGroupMembership,
    SyncJob,
)

connector = Connector.objects.get(pk=os.environ["CONNECTOR_ID"])
course_id = os.environ["EXPECTED_COURSE_ID"]
cohort_id = os.environ["EXPECTED_COHORT_ID"]

def catalogue_sync() -> None:
    """Queue and drain a catalogue job, which also mirrors the site groups (cohorts)."""
    SyncJob.objects.create(connector=connector, reason=SyncJob.Reason.MANUAL)
    call_command("engage_sync", "--once")


call_command("engage_sync", "--connector", str(connector.id), "--discover")
catalogue_sync()  # mirrors cohort names; members only arrive once a cohort is tracked
course = Course.objects.get(connector=connector, external_id=course_id)
course.tracked = True
course.save(update_fields=["tracked"])
site_group = SiteGroup.objects.get(connector=connector, external_id=cohort_id)
site_group.tracked = True
site_group.save(update_fields=["tracked"])

catalogue_sync()  # tracked cohort members
call_command("engage_sync", "--once")  # tracked course roster and groups

failed = list(SyncJob.objects.filter(connector=connector, status="failed"))
assert not failed, f"sync jobs failed: {[(job.error_code, job.reason) for job in failed]}"

roles = sorted(
    Enrollment.objects.filter(course=course, is_active=True).values_list("role", flat=True)
)
assert roles == ["learner", "learner", "learner", "teaching_staff"], roles

groups = {g.name: g for g in CourseGroup.objects.filter(course=course)}
assert set(groups) == {"Group A", "Group B"}, sorted(groups)
sizes = {
    name: CourseGroupMembership.objects.filter(group=group).count()
    for name, group in groups.items()
}
assert sizes == {"Group A": 2, "Group B": 1}, sizes

site_group.refresh_from_db()
assert site_group.name == "E2E Cohort"
assert SiteGroupMembership.objects.filter(site_group=site_group).count() == 2

print("moodle e2e sync assertions passed")
