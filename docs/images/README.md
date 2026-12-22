# README images

The ten images the [README](../../README.md) links to. Five were captured on 2026-12-02 from the one-command demo, four on 2026-12-01 from seeded fictional data, and the reports page on 2026-12-22 from the demo's seed. The README alt text describes what each image shows.

## How they were made

- **Demo captures** (`hero-light.png`, `events-phone-375-light.png`, `event-detail-phone-375-light.png`, `club-page-1280-light.png` and `event-poster-1280-light.png`, on 2026-12-02): the one-command demo (`make demo`, see [Try it in one command](../install/demo.md)), driven by Playwright with Chromium. Light theme, reduced motion, and the demo's "Try as" buttons, with no password. The browser runs in UTC, so the demo's times read the same everywhere. The demo was reset afterwards with `make demo-down`. The desktop events list is scrolled down 150 pixels, so the "Next up" banner, the cover pictures and "3 spots left" are all in view. The phone events list is scrolled down 420 CSS pixels to its first rows. The poster is captured at its `/events/<id>/poster` route, signed in as Omar Officer.
- **Hero composition** (Pillow): the 1280 x 800 events list scaled to 960 x 600 and placed at (56, 162) on a 1491 x 924 canvas, beside the phone event detail. The phone event detail is the 750 x 1624 capture scaled to 375 x 812 and placed at (1060, 56). Both have 14-pixel rounded corners and a 1-pixel border (#D4D9E0) on a #F4F6F8 background. Saved as a 256-colour PNG.
- **Check-in animation** (`checkin.gif`, on 2026-12-01; Pillow): five source frames on a 640 x 520 canvas. Pillow merged the two identical officer frames, so the file has four frames and lasts 7.0 seconds. The officer's Present screen (1280 x 800, scaled to 640 x 400) is shown for 2.8 seconds, then the student phone view (the 375 x 812 capture, cropped to its top 375 x 520) for 4.2 seconds. The room code stays the same across the animation, and only the countdown changes. The code came from a local demo and expired after 30 seconds. The check-in PIN is never on screen (the Present screen shows it only after the officer chooses "Show PIN").
- **Open edX** (`openedx-launch-1280-light.png`): the Tutor local stack with the demo course imported. The learner is the demo `student` account.
- **Moodle** (`moodle-connect-1280-light.png`): the site from `make moodle-dev` (Moodle 4.5), before the Connect step.
- **Reports page** (`reports-1280-light.png`, on 2026-12-22): the demo's own seed, unchanged (`engage_seed_showcase` on an empty database), on the local dev stack instead of Docker. Playwright with Chromium, in UTC, light theme, reduced motion, signed in with "Try as staff".
- **Everything else:** the Playwright harness against the local dev stack, with seeded fictional people (for example Ada Learner and Omar Officer). The involvement record was not retaken on 2026-12-02.

Reports use rollups from `engage_rollup_stats --from YYYY-MM-DD --to YYYY-MM-DD`. The command accepts complete days only, so the end date must be before today.

## Capture rules

- Light theme (`prefers-color-scheme: light`). Dark captures are not needed for the README.
- Viewport: 1280 pixels wide at 1x, or 375 pixels wide at 2x (750 pixels of device pixels). The hero's phone is the 2x capture reduced to 1x. A full-page capture keeps the 1280-pixel width.
- Seeded fictional data only. Do not use the Playwright test baselines. Use no real names or email addresses, and never show a check-in PIN.
- Still images are at most 150 KB each. The check-in animation is kept under 1.5 MB, and the set is kept under 1 MB in total. The stills captured on 2026-12-02 and 2026-12-22 are quantized to 256 colours with Pillow (median cut, no dithering).
- File names are kebab case under `docs/images/`, and the README links to them by these names.

## Captured images

| File | Bytes | Pixels | Route | Persona | What it shows |
| --- | --- | --- | --- | --- | --- |
| `hero-light.png` | 87,007 | 1491 x 924 | `/events` and `/events/<id>` | Learner | Composite. The desktop events list, scrolled to show the "Next up" banner, cover pictures and "3 spots left", beside a phone showing Intro to ROS 2 Build Night: a full event with a picture, "Free food" and "You're 2nd on the waitlist". |
| `checkin.gif` | 52,948 | 640 x 520 | `/events/<id>/check-in/present`, then `/events/<id>/check-in?code=` | Officer, then learner | Animated, 7.0 seconds, four frames. The Present screen with the room code and countdown, then the phone confirm page, the Check in tap and "You're checked in.". |
| `events-phone-375-light.png` | 56,623 | 750 x 1624 | `/events` | Learner | The events list, scrolled to its first rows. Each row has a picture. The Autonomous Rover Showcase shows "You're going", and Rover Parts Swap shows "3 spots left". |
| `event-detail-phone-375-light.png` | 67,402 | 750 x 1624 | `/events/<id>` | Learner | Intro to ROS 2 Build Night, a full event (12 of 12 going) with a picture, the Waitlist status and "Free food". The footer says "You're 2nd on the waitlist" and offers Leave waitlist. |
| `club-page-1280-light.png` | 82,359 | 1280 x 1591 | `/clubs/<slug>` | Learner | Full-page capture of the member view of Robotics & Autonomous Systems Society: the meeting time, the Member badge, Report and Leave club, two club updates, and the About section with a build log link and the group chat link, marked "Only members see this link.". |
| `event-poster-1280-light.png` | 62,950 | 1280 x 1344 | `/events/<id>/poster` | Officer | Full-page capture of the printable poster for Intro to ROS 2 Build Night: the event's picture, club, title, date, time and place, and a QR code with "Scan to see details and RSVP". The Print poster button is above the sheet. |
| `involvement-record-1280-light.png` | 79,138 | 1280 x 800 | `/me/record` | Learner | The "Checked in at a club event" badge, and Fall 2026 with three clubs (two officer seats and one membership). The "Events attended" heading is at the bottom edge. |
| `reports-1280-light.png` | 78,369 | 1280 x 2591 | `/manage/reports` | Staff | Full-page capture for 22 November to 21 December 2026: summary tiles, check-ins over time, figures by day, events by category, clubs by check-ins, and the CSV buttons. No club has a hidden count. |
| `moodle-connect-1280-light.png` | 58,318 | 1280 x 800 | Moodle site admin, Server, Connect to Engage (`local/engage/connect.php` on Moodle 4.5) | Moodle administrator | The Connect page before the connect step: "Not connected", and an empty invite URL field with a Connect button. |
| `openedx-launch-1280-light.png` | 58,070 | 1280 x 800 | `/c/<context id>/` after an LTI launch | Learner | The course space for the Engage demo course: the course card, "No upcoming events in this space yet", and "No clubs are linked to this course yet." |

The ten files total 683,184 bytes. The largest still image is 87,007 bytes (the hero).

Replaced on 2026-12-02: `hero-light.png`, `events-phone-375-light.png`, `event-detail-phone-375-light.png` and `club-page-1280-light.png` were recaptured from the demo. The club page is now a full-page capture. `event-poster-1280-light.png` was added on the same date.

Replaced on this date: `events-list-1280-light.png` (now part of `hero-light.png`) and `checkin-present-1280-light.png` (now part of `checkin.gif`). Both were removed.

Replaced on 2026-12-22: `reports-1280-light.png` was recaptured, because the page now explains which counts are hidden and shows exact events by category. It now shows the whole page.

## Status

All ten images are current. Five were captured on 2026-12-02, four on 2026-12-01, and the reports page on 2026-12-22.
