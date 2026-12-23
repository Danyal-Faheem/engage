# Install Engage with Open edX (Tutor)

The `tutor-contrib-engage` plugin deploys Engage alongside Open edX (Tutor 22.0.2, the version the plugin pins). It automates container orchestration, LMS OAuth2 client registration, LTI 1.3 passport generation, and demo courseware provisioning.

## Installation & Activation

Install the plugin into the Python environment where Tutor is installed:

```bash
# Install from a local repository checkout. Engage is not on PyPI; the tutor-contrib-engage wheel
# for v0.4.0 is also attached to its GitHub Release.
pip install -e ./tutor-plugin

# Enable the plugin
tutor plugins enable engage

# Save the configuration (generates high-entropy secrets and LTI IDs)
tutor config save
```

The plugin pins `tutor==22.0.2`. Installing it replaces any other Tutor version in that environment.

If the environment has no `pip` (a uv-managed venv, for example), run `uv pip install --python <tutor-venv>/bin/python -e ./tutor-plugin` instead.

**Build from source.** Without `ENGAGE_SOURCE_DIR`, Engage runs the image named by `ENGAGE_DOCKER_IMAGE` (`ghcr.io/danyal-faheem/engage:0.4.0` by default), and launch does not build it. If that GHCR package is private, Docker needs a login with read access to it. To run this checkout instead, set `ENGAGE_SOURCE_DIR` to the checkout and build the image before you launch:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
tutor images build engage
```

If `tutor images build engage` prints a buildx cache-import error, the error is not fatal.

## Platform Initialization

Launch the services, which also runs the automated cross-system provisioning:

```bash
# For local development:
tutor dev launch

# For local production / staging:
tutor local launch
```

`tutor local launch` asks "Are you configuring a production platform?". For local testing, answer `n`. That answer sets plain HTTP (`ENABLE_HTTPS=false`). The `-I` flag skips the questions and keeps the saved configuration, so it does not switch to plain HTTP.

For plain HTTP, run `tutor config save --set ENGAGE_INSECURE_LOCAL=true` before launching. Without it, Engage marks its session and CSRF cookies `Secure`, the browser drops them over `http://`, and the first admin sign-in fails with a 403. The flag takes effect only when `ENABLE_HTTPS` is false. It is for local testing only, never production.

During initialization, Tutor automatically:
1. Provisions the PostgreSQL database (`engage`) and a dedicated non-superuser role (`engage_app`).
2. Applies all Django schema migrations and runs the operational doctor (`manage.py engage_doctor`).
3. Provisions an OAuth2 Application in the Open edX LMS for silent user single sign-on.
4. Generates an LTI 1.3 Tool Registration and Deployment (`deployment_id = "1"`) linking Open edX with Engage.

The launch output can contain the generated OAuth and connector client secrets, because the LMS init task writes them into its command text. Do not paste launch output into tickets or chat.

To check the install, run the doctor: `tutor local exec engage python service/manage.py engage_doctor` (use `tutor dev exec` on a dev install). See [Operations](../operations.md) for what the checks mean.

## Install Notes

- **Missing `engage` database on Docker Desktop.** On a fresh install the `engage-postgres` container can report wrong ownership on its bind-mounted data directory (`data/engage-postgres`) and skip creating the `engage` database. The healthcheck does not detect it. If `launch` fails or `engage_doctor` reports a missing database, run `tutor local launch` again: the Engage init task creates the database.
- **LTI passport JWKS warning.** Open edX's LTI passport JWKS endpoint returns HTTP 500 until an LTI block using the passport has been rendered once, so `engage_doctor` may warn about it on a new install. View the demo course unit once to clear it. The init task does not fail on this warning.
- **Test mail to `example.com`.** In local tests the worker logs SMTP refusals for `example.com` recipients from Tutor's SMTP relay. This is expected. The worker retries each message, then marks it failed.

## First Engage Staff Account

The install does not create an Engage user. Once `tutor dev launch` or `tutor local launch` has finished, create the first account:

```bash
# For development:
tutor dev exec engage python service/manage.py createsuperuser

# For local production:
tutor local exec engage python service/manage.py createsuperuser
```

Enter an email address and a password when prompted. Engage uses the email as the login name. The account is a superuser and campus staff, so it can sign in at `/admin/login/` on the Engage host, and that session also signs the browser in to the Engage app. To make a learner who has already launched Engage campus staff, sign in to `/admin/` as this account, open **Users**, select the learner, tick **Staff status** and save.

Without a terminal, the interactive command prints "Superuser creation skipped due to not running in a TTY" and creates no account. Use the non-interactive form instead. Export `DJANGO_SUPERUSER_PASSWORD` in your shell first, then run:

```bash
tutor dev exec -T -e DJANGO_SUPERUSER_PASSWORD engage python service/manage.py createsuperuser --noinput --email <address>
```

For a local production install, use `tutor local exec` in place of `tutor dev exec`. The command prints "Superuser created successfully."

## Account Linking on First Open edX Launch

Open edX sends the learner's username in the launch only when the LTI block shares it, which is off by default. Without it, the first sign-in through Open edX shows an account link confirmation page. The learner confirms once and the Open edX identity is linked to their Engage account. When the username is shared, Engage checks it against the signed-in account instead, and a different account gets an "Account Linking Conflict" error.

## Importing the Showcase Demo Course

Engage includes an automated demo course (`course-v1:Engage+ENG101+Demo`) demonstrating courseware LTI integration, club widgets, and event discovery.

Run the import command targeting your environment:

```bash
# For development (engage.local.openedx.io:8010):
tutor engage import-demo-course --env dev

# For local production (configured ENGAGE_HOST with Caddy TLS):
tutor engage import-demo-course --env local
```

The import command dynamically unpacks the course archive in memory, templates the LTI launch and OIDC URLs using the active `ENGAGE_HOST` and scheme, streams the tar archive into the CMS modulestore without writing to the host, publishes the LTI consumer blocks, and auto-enrolls default student and admin users. For plain-HTTP `tutor local` testing (`ENABLE_HTTPS=false`), run `tutor config save --set ENGAGE_INSECURE_LOCAL=true` before launching (local testing only, never production).

A user that does not exist yet is reported by name in the import output, with the command that creates it. The import fails only when neither `admin` nor `student` exists. Create the missing users and run the import again. Tutor writes the password into the command text of `tutor dev do createuser`, so leave out `--password` and let Tutor prompt for it.

The demo course's LTI block shares the learner's username, so demo learners are matched directly and never see the account-link page.

The import also sets the tool keyset URL of that block, which the next section explains. Engage 0.3 left it blank. To correct a demo course from that version, run the import again, or set the fields by hand if you changed the course.

## Adding Engage to Your Course

Copy the **Engage Community Hub** component from the demo course and paste it into your course in Studio. Do not start from a new LTI Consumer component: Open edX gives it its own LTI passport and client ID, and Engage refuses launches from a client ID it does not know. A copy keeps the passport of the original.

### Set the tool keyset URL

Grades and Deep Linking need the address of Engage's public keys on the LTI component itself. The import sets it on the demo component, and a copy keeps it. Check it on a component that was made earlier or by hand:

1. In Studio, edit the component and open **Advantage Settings**.
2. Set **Tool Public Key Mode** to **Keyset URL**.
3. Set **Tool Keyset URL** to exactly `http://engage:8000/lti/jwks/`.
4. Select **Next**, then **Save**, and publish the unit.

Studio shows the first field only while **Deep linking**, **Names & Roles (NRPS)** or **Assignment and Grades** is on, and the second only in the mode **Keyset URL**.

Use this internal address also in production, and not Engage's public address. It is the value that init sets on the passport. If a component that shares the passport has another URL, Open edX creates a second passport with a new client ID for it, and Engage refuses its launches. Correcting the URL does not bring the old passport back, so replace that component with a new copy.

### Repair a course where it is blank

Launches still work without the URL, so you only notice it here:

- **Deep Linking:** when you submit the selection, Open edX answers with status 403 and "You don't have access to save LTI Content Items."
- **Grades:** no grade reaches Open edX. In the Engage admin, the job under **LTI > Ags score jobs** has the status "Failed", the error code `auth_failed` and the detail "Token endpoint rejected request (400)." This happens when the component is the only one that uses the passport: opening its unit in the LMS or in Studio then overwrites the URL on the passport with the blank one.

To repair it:

1. Set both fields on every Engage component of the course, as above, and publish. Do this first: a component that is still blank can clear the passport again.
2. Run init again, which resets the URL on the passport: `tutor local do init --limit=engage` (or `tutor dev do init --limit=engage`).
3. Send the failed grades again. Engage does not do this by itself. In the event's roster (**View Full Roster**), select **Void** and then **Restore** for each person whose grade is missing. Select **Restore** right away: while a check-in is void, Open edX can show a grade of 0, and Engage can remove a badge that the check-in earned and award it again later.

## Roster Sync

Engage syncs course rosters every six hours by default (the connector's sync interval). To sync one course now, run `tutor dev exec engage python service/manage.py engage_sync --course <course-uuid>` (or `tutor local exec` on a local install). The course UUID is in the URL of the course's page under **Connectors > Courses** in the Engage admin.

Engage reads the rosters over Tutor's own network, at `http://lms:8000`. Each init run sets this internal URL on the connector, so a private or `http://` LMS address needs no extra setting. Other installs: see [LMS Addresses](../operations.md#lms-addresses).

## Live Source Mounting (Development)

For developers actively modifying Engage source code while running Tutor, configure source directory mounting:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
tutor dev start -d engage
```

This mounts `/path/to/engage/service` directly into the container's `/app/service` workspace with live code reloading.
