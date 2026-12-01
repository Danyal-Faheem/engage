# LTI Advantage Dynamic Registration


An LMS that supports LTI Advantage Dynamic Registration (Moodle 3.10+, Canvas, and Brightspace — Brightspace Dynamic Registration is untested) can register with Engage from one URL, with no hand-copied keys. Open edX does not support it, so it keeps the Tutor-provisioned registration.

1. In Django admin, open **LTI › Registration invites › Add**, add an optional note and an optional login provider, and create the invite. The registration URL (`<ENGAGE_PUBLIC_BASE_URL>/lti/register/<token>/`) is shown once. Only a digest is stored, so a lost URL means a new invite. An invite works once and expires after 24 hours. **Registration URLs contain a live secret:** paste it straight into the LMS.
2. Paste the URL into the LMS as the LTI Advantage tool URL (in Moodle: Site administration › Plugins › External tool › Manage tools). The LMS adds `openid_configuration` and, usually, `registration_token`; Engage reads the platform's configuration, posts its own registration, and shows "Registered — waiting for approval by Engage staff".
3. In admin, select the new registration under **LTI registrations** and run **Approve and enable**. The confirmation page shows the platform, issuer and endpoints. Registrations created this way are disabled until then, so no launch is accepted before staff approve it.
4. If the LMS returned no deployment ID (Canvas does not), add the deployment under **LTI deployments**. Engage never trusts a new deployment ID automatically.

Engage only talks to the platform's `openid_configuration` and registration endpoint when the invite is valid, and it treats everything the platform sends as untrusted:

- The configuration URL must be `https` with no credentials or fragment, and must resolve only to public addresses. Loopback, private, link-local, carrier-grade NAT, multicast and reserved ranges (including IPv6 and IPv4-mapped forms) are refused. The host is resolved once and Engage connects to that address with the original host name in `Host` and TLS SNI, so a second DNS answer cannot redirect the request. The registration POST gets the same treatment.
- Redirects are never followed. Timeouts are 3 s to connect and 10 s to read. The configuration is capped at 256 KB and the registration response at 64 KB. Compressed responses are refused. Proxy variables are ignored. TLS uses the `REQUESTS_CA_BUNDLE` or `CURL_CA_BUNDLE` bundle if set, otherwise the bundled CA list, so an institution with a private CA configures it once for connectors and registration.
- The configuration's `issuer` must have the same scheme, host and port as the configuration URL, and `registration_endpoint` must be on the issuer's origin. The platform must offer `private_key_jwt` and `RS256`.
- Every URL Engage sends comes from `ENGAGE_PUBLIC_BASE_URL`, never from the request `Host` header. The tool `domain` is the host and port of that URL, because Moodle rejects a registration whose `domain` differs from its `target_link_uri`.
- Moodle shows the registration page inside an iframe on its Manage tools page, so the page's `frame-ancestors` is the validated issuer origin (and `'none'` before a configuration has been accepted). The page tells Moodle to close the frame with the `org.imsglobal.lti.close` message.
- Moodle creates the new tool as pending and with an embedded launch container. An admin must activate it and set "Launch container: New window"; the `local_engage` plugin automates this (see [Moodle](../lms/moodle.md#moodle)).
- The requested `email` claim makes Moodle send email addresses. Engage never links accounts by email, so a deployment that does not want addresses can drop `email` from the claims.
- The platform's `registration_token` is sent only as a Bearer header to its own registration endpoint. It, the `registration_access_token` and the invite token are never stored or written to Engage's logs.

A failed attempt, including a platform outage or a refusal, does not use up the invite, so you can retry. Failures show a stable code: `invite_invalid`, `config_unreachable`, `config_invalid`, `issuer_mismatch`, `registration_rejected`, `duplicate_registration`, `not_configured` (no usable `ENGAGE_PUBLIC_BASE_URL`), `method_not_allowed` or `internal_error`. Pages and logs never include upstream response text.

The registration URL and its `registration_token` travel in the request line. Engage's gunicorn logger already redacts the `/lti/register/` token from its own access and error logs, and the access format drops query strings. A reverse proxy in front of Engage still logs the full request URL unless you configure it, so have it redact or skip `/lti/register/` (path and query) and keep access logs private. Tutor's Caddy proxy snippet keeps the request `uri` field unchanged, so a Tutor install records the full URL until that log is filtered.

For a local moodle-docker stack on the same machine, set `DJANGO_DEBUG=1` and `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1`. Together they allow `http://` and loopback or private addresses for Dynamic Registration only. The override is refused at startup without `DJANGO_DEBUG=1`, and `engage_doctor` warns whenever it is on.
