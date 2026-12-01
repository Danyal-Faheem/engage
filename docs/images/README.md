# README screenshots

The nine images the [README](../../README.md) links to. All nine were captured on 2026-12-01 from seeded fictional data. The README alt text describes what each image shows.

## How they were made

- **Open edX** (`openedx-launch-1280-light.png`): the Tutor local stack with the demo course imported. The learner is the demo `student` account.
- **Moodle** (`moodle-connect-1280-light.png`): the site from `make moodle-dev` (Moodle 4.5), before the Connect step.
- **Everything else:** the Playwright harness against the local dev stack, with seeded fictional people (for example Ada Learner, Omar Officer and Dana Staff).

Reports use rollups from `engage_rollup_stats --from YYYY-MM-DD --to YYYY-MM-DD`. The command accepts complete days only, so the end date must be before today.

## Capture rules

- Light theme (`prefers-color-scheme: light`). Dark captures are not needed for the README.
- Viewport: 1280 pixels wide at 1x, or 375 pixels wide at 2x (750 pixels of device pixels).
- Seeded fictional data only. Do not use the Playwright test baselines. Use no real names or email addresses.
- Each file is at most 150 KB, and the set is at most 1 MB in total.
- File names are kebab case under `docs/images/`, and the README links to them by these names.

## Captured images

| File | Bytes | Pixels | Route | Persona | What it shows |
| --- | --- | --- | --- | --- | --- |
| `events-list-1280-light.png` (hero) | 76,396 | 1280 x 800 | `/events` | Learner | "Next up" banner, Upcoming, My RSVPs and Past tabs, filters, and events marked Checked in or Waitlist. |
| `events-phone-375-light.png` | 117,508 | 750 x 1624 | `/events` | Learner | The "Next up" banner, filters, and the first events of the list, one marked Checked in. |
| `event-detail-phone-375-light.png` | 133,882 | 750 x 1624 | `/events/<id>` | Learner | A full event (4 of 4 going) with "This event is full", the Join waitlist button, and Interested and Copy link actions. |
| `checkin-present-1280-light.png` | 34,936 | 1280 x 800 | `/events/<id>/check-in/present` | Officer | The Present screen for an event: a QR code, a room code, and a countdown to the next code. The PIN is not on screen. |
| `club-page-1280-light.png` | 85,273 | 1280 x 800 | `/clubs/<slug>` | Learner | The member view of a club: the Member badge, Report, Leave club, and two club updates. The shot has no Follow button. |
| `reports-1280-light.png` | 133,836 | 1280 x 1794 | `/manage/reports` | Staff | Full-page capture for 1 to 30 November 2026: summary tiles, check-ins over time, figures by day, and events by category. Counts of 1 to 4 show as `<5`. |
| `involvement-record-1280-light.png` | 79,138 | 1280 x 800 | `/me/record` | Learner | The "Checked in at a club event" badge, and Fall 2026 with three clubs (two officer seats and one membership). The "Events attended" heading is at the bottom edge. |
| `moodle-connect-1280-light.png` | 58,318 | 1280 x 800 | Moodle site admin, Server, Connect to Engage (`local/engage/connect.php` on Moodle 4.5) | Moodle administrator | The Connect page before the connect step: "Not connected", and an empty invite URL field with a Connect button. |
| `openedx-launch-1280-light.png` | 58,070 | 1280 x 800 | `/c/<context id>/` after an LTI launch | Learner | The course space for the Engage demo course: the course card, "No upcoming events in this space yet", and "No clubs are linked to this course yet." |

The nine files total 777,357 bytes. The largest is 133,882 bytes.

## Status

All nine images are captured, dated 2026-12-01.
