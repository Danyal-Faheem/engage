# Reports and exports

## Attendance Export

`GET /api/v1/events/<event-id>/attendance.csv` (trailing slash optional) streams one row per registration, including cancelled ones. Only global staff, or an active officer of the event's organization, can download it. Anyone else is refused.

For an event in a course space, group space or program space, the header is:

```csv
display_name,lms_username,registration_status,checked_in_at,voided
```

For any other event, the `lms_username` column is omitted:

```csv
display_name,registration_status,checked_in_at,voided
```

- `lms_username` is the LMS username from the connector mirror. Course staff can see it, so treat the file as personal data.
- `checked_in_at` is an ISO 8601 timestamp in the event's time zone, blank when not checked in. `voided` is `true` or `false`.
- Cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return are prefixed with an apostrophe.

`GET /api/v1/courses/<course-id>/attendance-summary/` returns registered and attended counts for each event in the course space. It is open to global staff and officers of the course space. Group and program space events are not included.

## Staff and officer reports

- **Campus reports** come from `GET /api/v1/reports/campus/`. Staff see them at `/manage/reports`.
- **Club reports** come from `GET /api/v1/reports/organizations/<id>/`. Officers see them at `/clubs/<slug>/reports`.
- **Daily rollups** (`CampusDailyStats` and `OrgDailyStats`) are built by the worker, which rolls up recent days on every pass. `engage_rollup_stats` rebuilds them from the past. See [Campus days](#campus-days).
- **Small counts.** Campus breakdowns return a count from 1 to 4 as suppressed, with no value (`service/src/engage/reports/services.py`, `SMALL_COUNT_THRESHOLD = 5`). Club reports show exact counts.
- **Event feedback** is not in the reports or their CSV files. It appears on the event page, for officers as an anonymous summary.
- **Downloads** of report CSVs have their own rate limit, the `report_export` scope, which uses `ENGAGE_THROTTLE_EXPORT`.

### Campus days

A rollup covers one day, from midnight to midnight in the campus time zone. The zone is `ENGAGE_TIME_ZONE`, or UTC when it is not set, and the date ranges on the report pages use it too.

Setting or changing the zone moves the last seven complete days by itself, and older days only when you rebuild them. See [Changing the campus time zone](../operations.md#changing-the-campus-time-zone).
