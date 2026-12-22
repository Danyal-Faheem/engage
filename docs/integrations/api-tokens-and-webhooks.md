# API tokens and webhooks

Staff can let other systems read published campus events and listed clubs, and be told when things change. Both are managed in Django admin under **Integrations**. Neither has a screen in the app.

## API tokens

- **Create:** Integrations → API tokens → Add. The token is shown once, on the page after saving. Engage stores only its SHA-256 digest. A token looks like `eng_` followed by 43 URL-safe characters.
- **Scopes:** A token is required. An anonymous `GET /api/v1/events/` gets `403`. `read:events` returns what an anonymous campus visitor could see, but only with a token: published, campus-audience events of listed, active clubs. Drafts, events waiting for review, members-only events and cancelled events are not returned. `read:organizations` returns listed, active clubs. There are no write scopes and no attendance export in v1.
- **Fields:** an event carries `id`, `title`, `description`, `category`, `starts_at`, `ends_at`, `timezone`, `location`, `url` (the event's page on the site, empty when the public site address is not set) and `organization` as `{id, name, slug}`. An organization carries `id`, `name`, `slug`, `tagline`, `description`, `category`, `logo_url` and `cover_image_url`. Contact details, member counts, creation and update dates, capacities, RSVP questions, waitlists and check-in codes are never returned to a token. Course spaces are never returned, by either endpoint.
- **Times:** `starts_at` and `ends_at` are in UTC and end in `Z`, whatever the campus time zone is. `timezone` is the zone to show them in. The `from` and `to` filters read a date, or a time without an offset, in the campus time zone, so send an offset to ask for exact hours.
- **Use:** send `Authorization: Bearer eng_…` to `GET /api/v1/events/`, `GET /api/v1/events/<id>/`, `GET /api/v1/organizations/` or `GET /api/v1/organizations/<id>/`. Other routes do not accept the token: they treat the request as anonymous, so a signed-in route answers `403`. A revoked, expired or unknown token gets `401`, and a method or action outside the list above is refused with `403`.
- **Limits:** each token has its own budget, `120/minute` (`api_token`), so one client cannot use up another's. `last_used_at` is updated at most once a minute.
- **Revoke:** select the token and run "Revoke selected tokens". It stops working at once and the revocation is audited. Tokens cannot be deleted, so their history stays.

## Webhooks

- **Create:** Integrations → Webhook endpoints → Add. Enter an `https` URL that resolves only to public addresses. Plain `http`, loopback, private and link-local addresses, and URLs with credentials are refused. The signing secret is shown once, on the page after saving.

  In development (`DJANGO_DEBUG=1`), `http://` URLs are accepted. Loopback and private addresses also need `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1`. Settings refuse that flag without `DJANGO_DEBUG`.
- **Delivery:** each event is a `POST` with a JSON body to every active endpoint subscribed to its type. The body is signed, as described below. A `2xx` response is success. Any other response, a timeout, or a redirect is retried with backoff, 30 s, 60 s, 120 s and then 240 s, for five attempts in all. Redirects are not followed, and a request times out after 10 seconds.
- **What is sent:** webhooks cover public clubs and campus events only, the same things an API token can read. An event is sent only when an anonymous visitor can see it: published, for campus, hosted by a listed, active club. Members-only events, unlisted clubs and course spaces are never sent, and neither are the registrations, check-ins and memberships that belong to them. A cancellation is sent for an event that was public before it was cancelled.
- **Auto-disable:** after 10 consecutive deliveries fail for their last time, the endpoint is disabled and the change is audited. Staff re-enable it in admin, which clears the count. A delivery that succeeds resets the count.
- **Headers:**
  - `Engage-Event`: the event type, for example `registration.created`.
  - `Engage-Delivery`: an id that stays the same across retries of one delivery. It is a convenience, and it is not signed. To discard duplicates, deduplicate on the `id` in the signed body: every retry of a delivery sends the same body, so the same `id`.
  - `Engage-Signature`: `t=<unix seconds>,v1=<hex>`, where `v1` is the HMAC-SHA256 of `<t>.<raw body>` keyed with the endpoint's secret. It is made fresh for each attempt.

| Event type | Sent when |
| --- | --- |
| `event.published` | A draft, or an event approved from review, becomes published. |
| `event.updated` | A published event changes its schedule, place or other calendar details. |
| `event.cancelled` | A published event is cancelled. |
| `registration.created` | Someone registers, or joins the waitlist (`data.status` is `registered` or `waitlisted`). |
| `registration.cancelled` | A registration is cancelled by the attendee or by staff. |
| `attendance.recorded` | Someone is checked in, by staff, a pass, or a self check-in, or a voided check-in is restored. |
| `attendance.voided` | A check-in is voided. |
| `membership.changed` | A membership is requested, approved, declined, left, removed or restored, or an officer role changes. |

Payload:

```json
{
  "id": "5f0c2d7e-6b1a-4a57-9d2e-3c1f0a8b9e10",
  "type": "registration.created",
  "created_at": "2026-12-01T10:16:49.123456+00:00",
  "data": {
    "id": "8a1e…",
    "event_id": "3b9d…",
    "user_id": "c4f2…",
    "status": "registered"
  }
}
```

Event deliveries carry `id`, `organization_id`, `title`, `status`, `audience`, `starts_at` and `ends_at`. Registration, attendance and membership deliveries carry ids and status fields only, and never a name or an email. Look up a person through the signed-in API if you need their details.

**`user_id` identifies a member.** It is the same in every delivery about that person, and Engage's club roster API returns it next to the person's name. A receiver can therefore build up a record of the public clubs someone joins and the campus events they sign up for and attend. Treat registration, attendance and membership deliveries as personal data, and add only endpoints for systems that campus staff have approved to hold it. Erasing an account in Engage sends no webhook, so a receiver has to delete its own copy.

Not announced in v1: waitlist promotions and seat offers, bulk publishing or cancelling of repeating-event dates, registrations cancelled as a side effect of an event's cancellation or an account erasure (the `event.cancelled` delivery covers the event), memberships created by a bulk space sync, and memberships that account erasure ends (set to "left", or an officer seat cleared).

## Verifying a signature

Verify against the raw request body, before any JSON parsing, using the secret shown when the endpoint was created. The check below also rejects a timestamp more than five minutes from the server's clock.

```python
import hashlib
import hmac
import time

TOLERANCE_SECONDS = 300


def verify_engage_signature(secret: str, header: str, raw_body: bytes) -> bool:
    """Return True when an Engage-Signature header matches the body and is recent."""
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    timestamp = parts.get("t", "")
    received = parts.get("v1", "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{timestamp}.".encode("utf-8") + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, received)
```

Reject the request when it returns `False`. Respond with any `2xx` status once the delivery is stored, and do the slow work afterwards, because a slow response is retried.
