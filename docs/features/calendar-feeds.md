# Calendar feeds

Students subscribe with a personal link, `GET /api/v1/me/calendar.ics?token=...`. The token is a bearer credential. My activity shows the link to its owner, resets it, and turns it off with `POST /api/v1/me/calendar-token/revoke/`; the old URL then returns `401`. Google Calendar and Outlook fetch subscribed feeds from their own servers, so they see the token too, and turning the link off stops them.

With `ENGAGE_PUBLIC_CALENDAR=1`, `GET /api/v1/calendar/campus.ics` and `GET /api/v1/calendar/clubs/<slug or id>.ics` serve public events without a sign-in. Drafts, cancelled events, members-only events and events of unlisted clubs never appear there.
