# Installing and operating local_engage

`local_engage` is the GPL-3.0-or-later Moodle companion plugin for Engage. It communicates with
Engage only over HTTP and LTI, so its licence is independent of the AGPL-3.0 Engage service.
Supported Moodle versions: 4.5 LTS, 5.2 and 5.3 LTS.

## 1. Install the plugin

Copy the plugin folder to `local/engage` (Moodle 4.5 to 5.0) or `public/local/engage` (Moodle
5.1 and later), then run the Moodle upgrade (`php admin/cli/upgrade.php --non-interactive`).
In the release zip the top folder is `engage/`.

## 2. Settings (Site administration > Plugins > Local plugins > Engage)

| Setting | Meaning |
|---|---|
| Engage base URL | The Engage origin, for example `https://engage.example.edu` (no path). |
| Engage login provider id | Optional UUID of the Moodle login provider in Engage. When set, the navigation link signs users in with their Moodle account. |
| Show Engage in navigation | Adds an "Engage" link to the primary navigation. |

## 3a. Connect from the browser (no shell)

Open *Site administration > Server > Connect to Engage* (needs `moodle/site:config`).

1. Paste the registration invite URL from Engage staff and press **Connect**. Moodle's own LTI
   Dynamic Registration runs in a frame on the page.
2. Engage staff approve the registration once in Engage.
3. Press **Finish setup** (optionally with the IP address Engage calls from). Moodle activates the
   tool, sets it to open in a new window, creates the connector account, role, service and token
   (and the `local_oauth2` client when installed), and sends the credentials to Engage in one
   request signed with Moodle's own LTI platform key. If Engage has not approved yet, the page says
   "waiting for approval": press **Check again**, or enable the scheduled task "Retry sending
   credentials to Engage" (disabled by default).
4. **Rotate credentials** issues a new token (and OAuth secret) and pushes it. **Disconnect**
   revokes the token and tells Engage, which turns off this site's sign-in provider and connector;
   the registration stays enabled. If Engage cannot be reached, ask Engage staff to turn off the
   sign-in provider and connector there. After a successful notice, **Finish setup** turns them
   back on.

The web service token stays in Moodle's token table and the OAuth secret in `local_oauth2`; the
plugin config keeps only the wizard state. Moodle's HTTP security settings apply to the push, so a
development site that talks to a local Engage must allow that host and port. The command-line
steps below remain the automation path and do the same work.

## 3. Register Moodle with Engage (no hand-copied keys)

1. Engage staff create a registration invite in Engage (Django admin, "Registration invites").
   The invite URL is shown once and is single use.
2. In Moodle open *Site administration > Plugins > Local plugins > Register Moodle with Engage*,
   paste the invite URL and press "Start registration". Moodle's own LTI Advantage flow does the
   protocol work inside a frame on that page (the same way Moodle's Manage tools page runs it), so
   Engage's "registration finished" message reaches the page; the invite is not stored by the plugin.
3. Engage staff approve the new registration in Engage. It is created disabled.
4. Back on the Moodle server, finish the tool configuration. This sets the launch container to
   "New window" and makes the tool available in the activity chooser:

   ```
   php local/engage/cli/finalize_registration.php --engage-url=https://engage.example.edu --activate
   ```

   `--activate` also moves a pending tool to active. Leave it out to activate by hand in
   *Site administration > Plugins > Activity modules > External tool > Manage tools*.

## 4. Provision the connector

```
umask 077
php local/engage/cli/provision.php --engage-url=https://engage.example.edu \
    --ip-restriction=203.0.113.7 \
    [--oauth --provider-id=<engage login provider uuid>] \
    [--hidden-courses] [--adopt-existing] > connector.json
chmod 600 connector.json   # holds the token and OAuth secret; delete it once the values are in the Engage environment
```

`--ip-restriction` is optional but strongly recommended: without it the command warns on stderr
that anyone holding the token can use it from anywhere.

The command is idempotent. Re-running it **rotates** the web service token (and the OAuth client
secret with `--oauth`), so update the Engage environment afterwards. Its only stdout output is
one JSON document containing secrets: keep it out of logs and version control, and put the values
in the Engage environment variables named in the Engage admin (`client_secret_env`).

What it creates:

* Web services and the REST protocol enabled (other protocols are kept).
* Role `engage_connector`, assignable at system level, holding exactly: `webservice/rest:use`,
  `moodle/course:view`, `moodle/course:enrolreview`, `moodle/user:viewdetails`,
  `moodle/cohort:view`, `moodle/site:accessallgroups` (plus `moodle/course:viewhiddencourses` with
  `--hidden-courses`). It does not hold `moodle/course:managegroups`.
* User `engage_connector` with manual authentication and a random password nobody knows (it never
  logs in; only its token is used). Moodle refuses tokens for `nologin` accounts, and for the
  `webservice` authentication plugin only on 5.3 unless an administrator enabled it site-wide, so
  manual is used. The plugin marks the account it creates with a user preference. If a user named
  `engage_connector` already exists that the plugin did not create, provisioning stops with an
  error rather than giving it the connector role (on a site with self-registration someone else
  may control the name). Pass `--adopt-existing` to take it over deliberately: its password is
  replaced and it must hold no other role assignment.
* The restricted external service `local_engage_connector` (declared in `db/services.php`) with
  exactly these functions: `core_course_get_courses_by_field`, `core_enrol_get_enrolled_users`,
  `core_cohort_search_cohorts`, `core_cohort_get_cohort_members` (the same four functions as Engage's
  Moodle adapter allowlist).
* A permanent token for that user, optionally restricted to the given IP addresses or CIDR ranges
  (use Engage's egress address).
* With `--oauth`, if the optional `local_oauth2` plugin is installed, an OAuth client `engage`
  (PKCE required, scopes `openid profile email`) with the redirect URI
  `<engage>/auth/callback/<provider-id>/`. `local_oauth2` has no API for this, so the plugin
  writes its client table directly. If `local_oauth2` is missing or its table differs, the exact
  manual steps are printed to stderr.

The connector token is not a general API token: it can only call the five functions above, as a
user with the capabilities listed. Moodle returns web service errors as HTTP 200 with a JSON
body; a missing capability can silently produce an empty roster, so check the Engage connector
health page after provisioning.

Group membership is read from the `groups` field of the enrolled-user rows, and group names
come from there too; no group-management function is exposed.

## 5. Navigation link

With the toggle on, signed-in non-guest users get an "Engage" link in the primary navigation.
Server-side node attributes do not survive Moodle's navigation rendering, so a small click
handler opens the link in a new tab (ctrl/cmd/shift-click keep their native behaviour). Without
JavaScript the link opens in the same tab.

## 6. Privacy

The plugin stores no personal data. It enables Engage to read user ids, full names, role
shortnames, group membership and (for tracked cohorts) cohort membership, and declares that in
its privacy provider. Moodle always returns the full name in enrolled-user rows.

## Development

PHPUnit and coding-style checks run through `moodle-plugin-ci` (see
`.github/workflows/moodle-plugin.yml`). To run PHPUnit locally, install the plugin in a Moodle
checkout with developer dependencies and run `vendor/bin/phpunit --testsuite local_engage_testsuite`.
