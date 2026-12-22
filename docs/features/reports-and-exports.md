# Reports and exports

## Attendance Export

`GET /api/v1/events/<event-id>/attendance.csv` (trailing slash optional) streams one row per registration, including cancelled ones. Only global staff, an active officer of the event's organization, or an active officer of a club that co-hosts the event can download it. Anyone else is refused.

For an event in a course space, group space or program space, the header is:

```csv
display_name,lms_username,registration_status,checked_in_at,voided
```

For any other event, there is no `lms_username` column, and a `source` column says where the check-in comes from:

```csv
display_name,registration_status,checked_in_at,voided,source
```

- `lms_username` is the LMS username from the connector mirror. Course staff can see it, so treat the file as personal data.
- `checked_in_at` is an ISO 8601 timestamp in the event's time zone, blank when not checked in. `voided` is `true` or `false`.
- `source` is `engage`, or `imported` for a check-in from a [file of another system](imports.md), which Engage did not verify. It is blank when there is no check-in.
- Cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return are prefixed with an apostrophe.

`GET /api/v1/courses/<course-id>/attendance-summary/` returns registered and attended counts for each published event in the course space. Drafts, events waiting for review and cancelled events are not included, and neither are group and program space events. It is open to global staff and officers of the course space. It counts everyone on the roster, so its figures can be higher than the [course-space report's](#staff-and-officer-reports).

## Staff and officer reports

- **Campus reports** come from `GET /api/v1/reports/campus/`. Staff see them at `/manage/reports`.
- **Club and course-space reports** come from `GET /api/v1/reports/organizations/<id>/`, for campus staff and the officers of that club or space. The page is `/clubs/<slug>/reports`, or `/c/<context>/clubs/<slug>/reports` inside a course. Teaching staff are officers of their course space unless `course_staff_manage_spaces` is off.
- **Course-space figures** count everyone in the space, course staff included, except students who turned off "Include me in course recommendations".
- **Daily rollups** (`CampusDailyStats` and `OrgDailyStats`) are built by the worker, which rolls up recent days on every pass. `engage_rollup_stats` rebuilds them from the past. See [Campus days](#campus-days).
- **Small counts.** The campus breakdown of clubs by check-ins returns a count from 1 to 4 as suppressed, with no value (`service/src/engage/reports/services.py`, `SMALL_COUNT_THRESHOLD = 5`). When the total would give a hidden count away, the next smallest count is suppressed too. The page and the CSV show both as `Hidden`, because the second one is not under 5. Totals, daily figures, events by category, and club and course-space reports are exact. [What this does not prevent](../privacy.md#81-analytics-reports) is in the privacy notes.
- **Long lists.** The page and the JSON list up to 20 clubs, and up to 20 events for a club or space. The CSV files have every row in the range.
- **Event feedback** is not in the reports or their CSV files. Officers see it on the event page, without names.
- **Downloads** of report CSVs have their own rate limit, the `report_export` scope, which uses `ENGAGE_THROTTLE_EXPORT`.

### Campus days

A rollup covers one day, from midnight to midnight in the campus time zone. The zone is `ENGAGE_TIME_ZONE`, or UTC when it is not set, and the date ranges on the report pages use it too.

Setting or changing the zone moves the last seven complete days by itself, and older days only when you rebuild them. See [Changing the campus time zone](../operations.md#changing-the-campus-time-zone).
