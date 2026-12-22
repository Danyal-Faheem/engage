# Canvas

Canvas has three independent parts. Set up only the ones you need: an LTI 1.3 tool for course launches, a developer key for *Sign in with Canvas*, and a connector for roster sync. The parts share only the Canvas site. The admin steps need a superuser account; on a dev stack, see [development](../development.md). What was checked against a live Canvas is listed under [What is verified](#what-is-verified).

**1. LTI 1.3 tool.** Use [Dynamic Registration](../integrations/lti-dynamic-registration.md#lti-advantage-dynamic-registration) where your Canvas release has it. The Canvas build used for the live check (a September 2022 source snapshot) has no Dynamic Registration, so the by-hand steps below are the ones that were run.

With Dynamic Registration:

- In Engage admin, create the invite. Optionally select the Canvas login provider on it: the registration takes that provider, and Engage uses its kind to recognise the registration as Canvas.
- In Canvas, add an **LTI Key** through its dynamic registration option and paste the registration URL. Menu labels differ between Canvas releases.
- Canvas returns no deployment ID through Dynamic Registration, so add the deployment under **LTI deployments** with the deployment ID that Canvas shows for the tool (see step 3 below).

By hand, which is what the live check ran:

1. In Canvas, create an **LTI key** with manual configuration. Set the launch URL (target link URI) to `<ENGAGE_PUBLIC_BASE_URL>/lti/launch/`, the OIDC login URL to `<ENGAGE_PUBLIC_BASE_URL>/lti/login/` and the redirect URI to `<ENGAGE_PUBLIC_BASE_URL>/lti/launch/`. Give Canvas Engage's public key from `<ENGAGE_PUBLIC_BASE_URL>/lti/jwks/` (the active `kid`). Paste the key rather than a JWKS URL: Canvas must be able to reach a URL, and a laptop install usually cannot be reached from the Canvas server. Add a **Course Navigation** placement (`LtiResourceLinkRequest`) and a **Link Selection** placement (`LtiDeepLinkingRequest`), both pointing at the launch URL, and the scopes Dynamic Registration asks for (`lti-nrps` `contextmembership.readonly`, `lti-ags` `lineitem`, `lineitem.readonly` and `score`).
2. Add the custom fields described below.
3. Turn the key and its account binding on, then install the app in a course by client ID. An install that fails with HTTP 422 usually means the binding is off. The course's Apps page shows the deployment ID as "Deployment id for <app>", and the Canvas API returns the same value as `deployment_id`.
4. In Engage admin, create an **LTI registration** with these values. Canvas shows no endpoint list for a manual key:
   - Issuer: `https://canvas.instructure.com`. Canvas signs every launch with this issuer (its `lti_iss` setting), whatever the site's own URL is.
   - Client ID: the key's ID.
   - Authorization endpoint: `<canvas>/api/lti/authorize_redirect`.
   - Token endpoint: `<canvas>/login/oauth2/token`.
   - JWKS endpoint: `<canvas>/api/lti/security/jwks`. Engage verifies Canvas's signed launches with these keys.

   Then add the deployment ID from step 3. `platform_family` is read-only and only Dynamic Registration sets it. Engage treats a registration as Canvas when its login provider is Canvas or its issuer is `https://canvas.instructure.com`, so set the login provider on a manual registration.

**New window.** Set the course navigation placement to open in a new window (`windowTarget=_blank`). The link then opens in a new tab. Canvas still marks each resource-link launch as framed (`launch_presentation.document_target` is `iframe` in this build), so Engage shows its short "Open Engage" page and opens its own tab. That is the path the live check used, and it works. Engage's direct redirect for `document_target=window` is not reached on Canvas. The reason for a new tab is in [Why Engage MUST Open in a New Window](../lms-placement.md#why-engage-must-open-in-a-new-window-target_blank).

Dynamic Registration requests two custom fields. On a manual key, enter them in the key's custom fields, one per line: `canvas_course_id=$Canvas.course.id` links a launch to its Canvas course; without it the launch works but is not linked to a course. `canvas_user_id=$Canvas.user.id` names the learner who launched, so a Canvas sign-in by anyone else is refused. Without it, the first Canvas sign-in after a launch asks the learner to confirm the link.

**2. Sign in with Canvas.**

1. In Engage admin, create a **Login provider** of kind `canvas`. Its *Base URL* is your institution's Canvas URL, not `canvas.instructure.com`, because Engage uses that URL to tell institutions apart. *Client ID* is the developer key's ID, and *Client secret env* names the variable that holds its secret. The provider's UUID is in its admin URL.
2. In Canvas, add a **Developer Key** of type **API Key** with the redirect URI `<ENGAGE_PUBLIC_BASE_URL>/auth/callback/<provider-uuid>/`. Engage builds the callback URL from the host a request arrives on, so reach Engage at the origin in `ENGAGE_PUBLIC_BASE_URL`.
3. Engage requests only the `/auth/userinfo` scope and does not use PKCE. If Canvas enforces scopes on the key, allow that scope. The live check's key did not enforce scopes (*Require scopes* was off), so the request was accepted without a scope check. The profile call that fills in name and email is best effort: if it fails, sign-in uses the user ID in the token response.
4. Put the secret in the variable named in step 1 and restart the web service, which reads its environment only at startup.

**3. Canvas connector (roster sync).** Run the `manage.py` commands from the repository root with `uv run --package engage-service python service/manage.py ...`, or activate the project environment first.

1. Create an access token for a staff user who can read the courses, enrolments and sections of the accounts you sync. Put it in an environment variable and name that variable in *Client secret env*. Engage sends it as a Bearer token.
2. In Engage admin, add a connector of kind **Canvas**. Its *Login provider* is the Canvas provider above, since learners map through it. *Base URL* is the Canvas site and must be `https://` outside `DJANGO_DEBUG`; the same applies to *Internal base URL*, which you need only when Canvas has a private address (see [LMS Addresses](../operations.md#lms-addresses)). *External account ID* is `self` (the default when blank) or your Canvas account ID. Leave *Client ID* blank, because the Canvas connector uses only the token.
3. Run `uv run --package engage-service python service/manage.py engage_sync --discover --connector <connector-uuid>` to list the catalogue, then track courses in the Course admin. A launch also tracks a course when the connector has launch tracking on and an LTI registration.
4. Before `engage_doctor` can pass, set `ENGAGE_SECRETS_KEY` and a public `ENGAGE_PUBLIC_BASE_URL`, and run `uv run --package engage-service python service/manage.py engage_rotate_tool_key --if-missing`. Without a tool key the doctor fails with "No active LTI tool key", even on a Canvas-only install. Then start the worker and run `engage_doctor` with network checks, as for other connectors.

The connector only reads courses, enrolments and sections. Observer enrolments are skipped, so observers get no course memberships (see [`docs/privacy.md`](../privacy.md) §2.2).

**Theme.** The Canvas look applies automatically only when every enabled connector is a Canvas connector. Otherwise it stays neutral unless you set `ENGAGE_THEME_PRESET=canvas`.

### Testing without Canvas

The fake Canvas harness runs the Canvas sign-in and roster sync without a Canvas site. Its setup steps are in [development](../development.md#fake-lms-and-fake-canvas-for-manual-testing). The fixed values are in `service/src/engage/fake_canvas/views.py`: client ID `fake-canvas-oauth-client`, OAuth secret `fake-canvas-oauth-secret` and API token `fake-canvas-api-token`.

### What is verified

**Live Canvas (1 December 2026).** Engage was run against a Canvas built from the `wehostasia/canvas-lms-prod` image. Its source is dated 29 September 2022 (Rails 6.1, Ruby 2.7.5) and has no release tag, and the Canvas UI shows no version, so treat this as "Canvas as of September 2022". PostgreSQL 14 and Redis 7 backed it. Using a teacher, a student and one course, these passed:

- A by-hand LTI 1.3 key installed in the course by client ID. The teacher and the student each launched Engage from the course navigation and reached the course space, with "Back to course" and the course name shown.
- Sign in with Canvas for the student, through the OAuth code exchange and the first-launch account link.
- Roster sync: `engage_sync` added a student enrolled in Canvas and deactivated the mirror row after the enrolment was removed. Enrolments were picked up with no unresolved users.
- RSVP and a PIN check-in to a course-launched club event.

**Not verified on live Canvas:**

- Dynamic Registration, because the build has none. Its code is covered by tests against a Canvas-shaped fake platform only.
- Canvas fetching Engage's JWKS by URL (the live key had its public key pasted), and Engage calling Canvas's token endpoint for LTI NRPS or AGS (the launch did not need it).
- Deep Linking (Link Selection) from a live Canvas, and a launch refused because its `canvas_user_id` belongs to someone else.
- Scope enforcement on the OAuth key, observers, sections, and a hosted `*.instructure.com` site.

A Canvas built from source needs LTI signing keys in `config/dynamic_settings.yml`. Without a `production` section, `/api/lti/security/jwks` returns an empty key set, so no launch can be verified.

**Automated tests** cover Canvas OAuth sign-in and REST sync against `engage.fake_canvas` (service tests and `frontend/e2e/canvas-flow.spec.ts`), Dynamic Registration against a Canvas-shaped fake platform, and the `canvas_course_id` launch claim.
