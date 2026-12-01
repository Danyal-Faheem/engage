# Install Engage with Open edX (Tutor)

The `tutor-contrib-engage` plugin deploys Engage alongside Open edX (Tutor 22.0.2, the version the plugin pins). It automates container orchestration, LMS OAuth2 client registration, LTI 1.3 passport generation, and demo courseware provisioning.

## Installation & Activation

Install the plugin into the Python environment where Tutor is installed:

```bash
# Pre-release (0.1.0-rc.2): not yet published on PyPI.
# Install from a local repository checkout (or from the GitHub Release wheel once v0.1.0 is published):
pip install -e ./tutor-plugin

# Enable the plugin
tutor plugins enable engage

# Save the configuration (generates high-entropy secrets and LTI IDs)
tutor config save
```

The plugin pins `tutor==22.0.2`. Installing it replaces any other Tutor version in that environment.

**Build from source until the release image exists.** Until a release image is published to ghcr.io for your version, launch does not build Engage. Set `ENGAGE_SOURCE_DIR` to a checkout and build the image before you launch:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
tutor images build engage
```

## Platform Initialization

Launch the services, which also runs the automated cross-system provisioning:

```bash
# For local development:
tutor dev launch

# For local production / staging:
tutor local launch
```

During initialization, Tutor automatically:
1. Provisions the PostgreSQL database (`engage`) and a dedicated non-superuser role (`engage_app`).
2. Applies all Django schema migrations and runs the operational doctor (`manage.py engage_doctor`).
3. Provisions an OAuth2 Application in the Open edX LMS for silent user single sign-on.
4. Generates an LTI 1.3 Tool Registration and Deployment (`deployment_id = "1"`) linking Open edX with Engage.

## Pre-release Install Notes

- **Missing `engage` database on Docker Desktop.** On a fresh install the `engage-postgres` container can report wrong ownership on its bind-mounted data directory (`data/engage-postgres`) and skip creating the `engage` database. The healthcheck does not detect it. If `launch` fails or `engage_doctor` reports a missing database, run `tutor local launch` again: the Engage init task creates the database.
- **LTI passport JWKS warning.** Open edX's LTI passport JWKS endpoint returns HTTP 500 until an LTI block using the passport has been rendered once, so `engage_doctor` may warn about it on a new install. View the demo course unit once to clear it. The init task does not fail on this warning.

## First Engage Staff Account

The install does not create an Engage user. Once `tutor dev launch` or `tutor local launch` has finished, create the first account:

```bash
# For development:
tutor dev exec engage python service/manage.py createsuperuser

# For local production:
tutor local exec engage python service/manage.py createsuperuser
```

Enter an email address and a password when prompted. Engage uses the email as the login name. The account is a superuser and campus staff, so it can sign in at `/admin/login/` on the Engage host, and that session also signs the browser in to the Engage app. To make a learner who has already launched Engage campus staff, sign in to `/admin/` as this account, open **Users**, select the learner, tick **Staff status** and save.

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

A user that does not exist yet is reported by name in the import output, with the command that creates it. The import fails only when neither `admin` nor `student` exists. Create the missing users and run the import again.

## Live Source Mounting (Development)

For developers actively modifying Engage source code while running Tutor, configure source directory mounting:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
tutor dev start -d engage
```

This mounts `/path/to/engage/service` directly into the container's `/app/service` workspace with live code reloading.
