# Canvas

Canvas has three independent parts. Set up only the ones you need: an LTI 1.3 tool for course launches, a developer key for *Sign in with Canvas*, and a connector for roster sync. The parts share only the Canvas site. The admin steps need a superuser account; on a dev stack, see [development](../development.md). Engage has not yet been run against a live Canvas instance (see [What is verified](#what-is-verified)).

**1. LTI 1.3 tool.** Use [Dynamic Registration](../integrations/lti-dynamic-registration.md#lti-advantage-dynamic-registration) where you can. Canvas-specific steps:

- In Engage admin, create the invite. Optionally select the Canvas login provider on it: the registration takes that provider, and Engage uses its kind to recognise the registration as Canvas.
- In Canvas, add an **LTI Key** through its dynamic registration option and paste the registration URL. Menu labels differ between Canvas releases.
- Canvas returns no deployment ID, so add the deployment under **LTI deployments** with the deployment ID that Canvas shows for the tool.
- Set the placement to open in a **new window** (`target="_blank"`), never in a frame. See [Why Engage MUST Open in a New Window](../lms-placement.md#why-engage-must-open-in-a-new-window-target_blank).

Without Dynamic Registration, create the LTI key by hand in Canvas with the launch URL `<ENGAGE_PUBLIC_BASE_URL>/lti/launch/`, the OIDC login URL `<ENGAGE_PUBLIC_BASE_URL>/lti/login/` and the JWKS URL `<ENGAGE_PUBLIC_BASE_URL>/lti/jwks/`. Then, in Engage admin, create an **LTI registration** with the issuer, client ID, and the authorization, token and JWKS endpoints that Canvas shows for the key, and add its deployment. `platform_family` is read-only and only Dynamic Registration sets it. Engage treats a registration as Canvas when its login provider is Canvas or its issuer is `https://canvas.instructure.com`, so set the login provider on a manual registration.

Dynamic Registration requests these two custom fields. On a manual key, add them to the tool yourself. `canvas_course_id=$Canvas.course.id` links a launch to its Canvas course; without it the launch works but is not linked to a course. `canvas_user_id=$Canvas.user.id` names the learner who launched, so a Canvas sign-in by anyone else is refused. Without it, the first Canvas sign-in after a launch asks the learner to confirm the link.

**2. Sign in with Canvas.**

1. In Engage admin, create a **Login provider** of kind `canvas`. Its *Base URL* is your institution's Canvas URL, not `canvas.instructure.com`, because Engage uses that URL to tell institutions apart. *Client ID* is the developer key's ID, and *Client secret env* names the variable that holds its secret. The provider's UUID is in its admin URL.
2. In Canvas, add a **Developer Key** of type **API Key** with the redirect URI `<ENGAGE_PUBLIC_BASE_URL>/auth/callback/<provider-uuid>/`. Engage builds the callback URL from the host a request arrives on, so reach Engage at the origin in `ENGAGE_PUBLIC_BASE_URL`.
3. Engage requests only the `/auth/userinfo` scope and does not use PKCE. If Canvas enforces scopes on the key, allow that scope. The profile call that fills in name and email is best effort: if it fails, sign-in uses the user ID in the token response.
4. Put the secret in the variable named in step 1 and restart the web service, which reads its environment only at startup.

**3. Canvas connector (roster sync).** Run the `manage.py` commands from the repository root with `uv run --package engage-service python service/manage.py ...`, or activate the project environment first.

1. Create an access token for a staff user who can read the courses, enrolments and sections of the accounts you sync. Put it in an environment variable and name that variable in *Client secret env*. Engage sends it as a Bearer token.
2. In Engage admin, add a connector of kind **Canvas**. Its *Login provider* is the Canvas provider above, since learners map through it. *Base URL* is the Canvas site and must be `https://` outside `DJANGO_DEBUG`; the same applies to *Internal base URL*, which is optional. *External account ID* is `self` (the default when blank) or your Canvas account ID. Leave *Client ID* blank, because the Canvas connector uses only the token.
3. Run `uv run --package engage-service python service/manage.py engage_sync --discover --connector <connector-uuid>` to list the catalogue, then track courses in the Course admin. A launch also tracks a course when the connector has launch tracking on and an LTI registration.
4. Before `engage_doctor` can pass, set `ENGAGE_SECRETS_KEY` and a public `ENGAGE_PUBLIC_BASE_URL`, and run `uv run --package engage-service python service/manage.py engage_rotate_tool_key --if-missing`. Without a tool key the doctor fails with "No active LTI tool key", even on a Canvas-only install. Then start the worker and run `engage_doctor` with network checks, as for other connectors.

The connector only reads courses, enrolments and sections. Observer enrolments are skipped, so observers get no course memberships (see [`docs/privacy.md`](../privacy.md) §2.2).

**Theme.** The Canvas look applies automatically only when every enabled connector is a Canvas connector. Otherwise it stays neutral unless you set `ENGAGE_THEME_PRESET=canvas`.

### Testing without Canvas

The fake Canvas harness runs the Canvas sign-in and roster sync without a Canvas site. Its setup steps are in [development](../development.md#fake-lms-and-fake-canvas-for-manual-testing). The fixed values are in `service/src/engage/fake_canvas/views.py`: client ID `fake-canvas-oauth-client`, OAuth secret `fake-canvas-oauth-secret` and API token `fake-canvas-api-token`.

### What is verified

- Automated tests cover Canvas OAuth sign-in and REST sync against `engage.fake_canvas` (service tests and `frontend/e2e/canvas-flow.spec.ts`), Dynamic Registration against a Canvas-shaped fake platform, and the `canvas_course_id` launch claim.
- Not verified: live Canvas. The menu labels, scope behaviour and endpoint values above come from the code and Canvas's documentation. Check them against your Canvas release before you rely on them.
