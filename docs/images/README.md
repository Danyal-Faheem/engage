# Screenshots the README needs

Every image below is referenced from the [README](../../README.md). The files are not captured yet, so the image links in the README return 404 until they are added. This is expected on this branch.

## Capture rules

- Light theme (`prefers-color-scheme: light`). Dark captures are not needed for the README.
- Viewport: 1280 pixels wide at 1x, or 375 pixels wide at 2x (750 pixels of device pixels).
- Capture from seeded fake data only. Do not use the Playwright test baselines, and use no real names or email addresses.
- Each file is at most 150 KB, and the set is at most 1 MB in total.
- Use the file names exactly as listed here, in kebab case under `docs/images/`.

## Required images

| File | Screen | Route | Viewport | Persona | Seed data needed |
| --- | --- | --- | --- | --- | --- |
| `events-list-1280-light.png` (hero) | Events list | `/events` | 1280, 1x | Learner | Demo seed with at least 8 upcoming campus events from listed clubs, some with RSVP status and some full |
| `events-phone-375-light.png` | Events list on a phone | `/events` | 375, 2x | Learner | Same as the hero capture |
| `event-detail-phone-375-light.png` | Event detail with RSVP and waitlist | `/events/<id>` | 375, 2x | Learner | A full event with capacity reached, so the waitlist button shows |
| `checkin-present-1280-light.png` | Present check-in screen with room code | `/events/<id>/check-in/present` | 1280, 1x | Officer | An event that starts within the check-in window, with a room code and the PIN hidden |
| `club-page-1280-light.png` | Club page with updates and follow button | `/clubs/<slug>` | 1280, 1x | Learner | A listed club with at least two updates and at least one member-only update |
| `reports-1280-light.png` | Staff campus reports | `/manage/reports` | 1280, 1x | Staff | Two or more weeks of registrations and attendance, with rollups built by `engage_rollup_stats`, and at least one suppressed breakdown count |
| `involvement-record-1280-light.png` | Involvement record | `/me/record` | 1280, 1x | Learner | Memberships in two clubs, attended events in two terms, one officer seat and one badge award |
| `moodle-connect-1280-light.png` | Moodle "Connect to Engage" page | Moodle site admin, Server > Engage > Connect to Engage (`local/engage/connect.php` or `public/local/engage/connect.php` on Moodle 5.1+) | 1280, 1x | Moodle administrator | A Moodle site from `make moodle-dev`, before the connect step |
| `openedx-launch-1280-light.png` | Engage opened from an Open edX course | `/c/<context id>/` after an LTI launch | 1280, 1x | Learner | The demo course from `tutor engage import-demo-course --env dev`, with an Engage account for the learner |

## Status

All nine images are pending capture. None has been captured on this branch.
