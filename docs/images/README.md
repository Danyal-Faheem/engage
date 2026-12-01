# README images

The nine images the [README](../../README.md) links to. All nine were captured on 2026-12-01 from seeded fictional data. The README alt text describes what each image shows.

## How they were made

- **Hero** (`hero-light.png`) and **check-in animation** (`checkin.gif`): the one-command demo (`make demo`, see [Try it in one command](../install/demo.md)), driven by Playwright with Chromium. Light theme, reduced motion, and the demo's "Try as" buttons, with no password. Captured in this order: the student events list and phone event detail, then the officer's Present screen and the student's check-in page. The demo was reset afterwards with `make demo-down`.
- **Hero composition** (Pillow): the 1280 x 800 events list scaled to 960 x 600, beside the phone event detail cropped to one 375 x 812 phone viewport and scaled to 1x. Both have 14-pixel rounded corners and a 1-pixel border on a plain neutral background. Saved as a 256-colour PNG.
- **Check-in animation** (Pillow): five source frames on a 640 x 520 canvas. Pillow merged the two identical officer frames, so the file has four frames and lasts 7.0 seconds. The officer's Present screen (1280 x 800, scaled to 640 x 400) is shown for 2.8 seconds, then the student phone view (the 375 x 812 capture, cropped to its top 375 x 520) for 4.2 seconds. The room code stays the same across the animation, and only the countdown changes. The code came from a local demo and expired after 30 seconds. The check-in PIN is never on screen (the Present screen shows it only after the officer chooses "Show PIN").
- **Open edX** (`openedx-launch-1280-light.png`): the Tutor local stack with the demo course imported. The learner is the demo `student` account.
- **Moodle** (`moodle-connect-1280-light.png`): the site from `make moodle-dev` (Moodle 4.5), before the Connect step.
- **Everything else:** the Playwright harness against the local dev stack, with seeded fictional people (for example Ada Learner, Omar Officer and Dana Staff).

Reports use rollups from `engage_rollup_stats --from YYYY-MM-DD --to YYYY-MM-DD`. The command accepts complete days only, so the end date must be before today.

## Capture rules

- Light theme (`prefers-color-scheme: light`). Dark captures are not needed for the README.
- Viewport: 1280 pixels wide at 1x, or 375 pixels wide at 2x (750 pixels of device pixels). The hero's phone is the 2x capture reduced to 1x.
- Seeded fictional data only. Do not use the Playwright test baselines. Use no real names or email addresses.
- Still images are at most 150 KB each. The check-in animation is kept under 1.5 MB, and the set is kept under 1 MB in total.
- File names are kebab case under `docs/images/`, and the README links to them by these names.

## Captured images

| File | Bytes | Pixels | Route | Persona | What it shows |
| --- | --- | --- | --- | --- | --- |
| `hero-light.png` | 49,998 | 1491 x 924 | `/events` and `/events/<id>` | Learner | Composite. The desktop events list, with the "Next up" banner and the Upcoming list, beside a phone showing a full event with "You're 2nd on the waitlist". |
| `checkin.gif` | 76,951 | 640 x 520 | `/events/<id>/check-in/present`, then `/events/<id>/check-in?code=` | Officer, then learner | Animated, 7.0 seconds, four frames. The Present screen with the room code and countdown, then the phone confirm page, the Check in tap and "You're checked in.". |
| `events-phone-375-light.png` | 117,508 | 750 x 1624 | `/events` | Learner | The "Next up" banner, filters, and the first events of the list, one marked Checked in. |
| `event-detail-phone-375-light.png` | 133,882 | 750 x 1624 | `/events/<id>` | Learner | A full event (4 of 4 going) with "This event is full", the Join waitlist button, and Interested and Copy link actions. |
| `club-page-1280-light.png` | 85,273 | 1280 x 800 | `/clubs/<slug>` | Learner | The member view of a club: the Member badge, Report, Leave club, and two club updates. The shot has no Follow button. |
| `involvement-record-1280-light.png` | 79,138 | 1280 x 800 | `/me/record` | Learner | The "Checked in at a club event" badge, and Fall 2026 with three clubs (two officer seats and one membership). The "Events attended" heading is at the bottom edge. |
| `reports-1280-light.png` | 133,836 | 1280 x 1794 | `/manage/reports` | Staff | Full-page capture for 1 to 30 November 2026: summary tiles, check-ins over time, figures by day, and events by category. Counts of 1 to 4 show as `<5`. |
| `moodle-connect-1280-light.png` | 58,318 | 1280 x 800 | Moodle site admin, Server, Connect to Engage (`local/engage/connect.php` on Moodle 4.5) | Moodle administrator | The Connect page before the connect step: "Not connected", and an empty invite URL field with a Connect button. |
| `openedx-launch-1280-light.png` | 58,070 | 1280 x 800 | `/c/<context id>/` after an LTI launch | Learner | The course space for the Engage demo course: the course card, "No upcoming events in this space yet", and "No clubs are linked to this course yet." |

The nine files total 792,974 bytes. The largest still image is 133,882 bytes.

Replaced on this date: `events-list-1280-light.png` (now part of `hero-light.png`) and `checkin-present-1280-light.png` (now part of `checkin.gif`). Both were removed.

## Status

All nine images are current as of 2026-12-01.
