# tutor-contrib-engage

`tutor-contrib-engage` is a [Tutor](https://docs.tutor.edly.io/) plugin that integrates the **Engage** campus community platform with **Open edX** using LTI 1.3.

---

## Features

- **Automated Service Management**: Runs Engage and its dedicated PostgreSQL database within the Tutor environment (`dev` and `local`).
- **Zero-Touch LTI 1.3 Auto-Configuration**: Automatically generates Open edX RSA 2048 keys, configures `Lti1p3Passport` in LMS, and registers Open edX as a trusted platform in Engage during platform initialization.
- **Demo Course Import CLI**: Provides a single CLI command (`tutor engage import-demo-course`) to bundle, upload, and import an Engage showcase course directly into Open edX Studio and LMS.

---

## Installation & Setup

### 1. Install the Plugin

Install `tutor-contrib-engage` into your Tutor Python environment:

```bash
pip install ./tutor-plugin
```

Or in editable development mode:

```bash
pip install -e ./tutor-plugin
```

### 2. Enable the Plugin & Save Configuration

Enable the plugin and render your Tutor environment:

```bash
tutor plugins enable engage
tutor config save
```

For live development with source mounting in `tutor dev`, configure `ENGAGE_SOURCE_DIR`:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage
```

With `ENGAGE_SOURCE_DIR` set, `tutor dev` mounts the checkout's `service/` and `frontend/` into the `engage` container. To serve your frontend changes, run `make frontend-build` in the checkout; the container then serves `frontend/dist` instead of the SPA baked into the image. Restart the `engage` service if the page does not pick up the new build.

### 3. Launch Open edX

Launch the development or production stack:

```bash
# For development
tutor dev launch

# Or for local production
tutor local launch
```

During initialization tasks (`do init`), the plugin automatically:
1. Bootstraps the `engage_app` role on PostgreSQL and applies all Engage Django migrations.
2. Creates an `Lti1p3Passport` in Open edX with an RSA 2048 keypair.
3. Registers the Open edX platform and default deployment in Engage's database with container-internal network fallback (`http://lms:8000/...`).

---

## Showcase Demo Course

The plugin includes a ready-to-run demo course (`course-v1:Engage+ENG101+Demo`) pre-configured with:
- An **Engage Community Hub** unit embedded via LTI 1.3 (`lti_consumer` XBlock).
- Automatic parameter synchronization linking the course unit to Engage.
- Auto-enrollment for default users (`admin` and `student`).

To import the demo course:

```bash
# In development environment:
tutor engage import-demo-course --env dev

# In local production environment:
tutor engage import-demo-course --env local
```

Once imported, learners can access the Engage community immediately:
- **Courseware Link**: `http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/`
- **Studio Link**: `http://studio.local.openedx.io:8001/course/course-v1:Engage+ENG101+Demo`

---

## Configuration Variables

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `ENGAGE_HOST` | `engage.{{ LMS_HOST }}` | Hostname for the Engage web service. |
| `ENGAGE_DEV_PORT` | `8010` | Port for the Engage dev service on host (`http://engage.local.openedx.io:8010`). |
| `ENGAGE_LTI_CLIENT_ID` | Random per install (`{{ 32\|random_string }}`) | LTI 1.3 Client ID registered with Open edX. |
| `ENGAGE_LTI_PASSPORT_ID` | Random UUID per install (`{{ 4\|uuid }}`) | UUID of the Open edX `Lti1p3Passport`. |
| `ENGAGE_LTI_DEPLOYMENT_ID`| `1` | LTI 1.3 deployment ID. Fixed: Open edX sends `1` for passport-based tools. |
| `ENGAGE_DOCKER_IMAGE` | `ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}` | Docker image for Engage service. |
| `ENGAGE_POSTGRES_IMAGE` | `postgres:16.4-bookworm` | Docker image for Engage database. |

---

## Running Plugin Tests

Run the test suite from the repository root:

```bash
DJANGO_DEBUG=1 DJANGO_SECRET_KEY=testing uv run --locked --package tutor-contrib-engage --with pytest python -m pytest tutor-plugin/tests/
```
