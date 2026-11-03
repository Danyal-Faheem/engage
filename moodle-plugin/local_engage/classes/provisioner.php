<?php
// SPDX-License-Identifier: GPL-3.0-or-later
// This file is part of Moodle - http://moodle.org/
//
// Moodle is free software: you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation, either version 3 of the License, or
// (at your option) any later version.
//
// Moodle is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License
// along with Moodle.  If not, see <http://www.gnu.org/licenses/>.

namespace local_engage;

defined('MOODLE_INTERNAL') || die();

/**
 * Creates and maintains the Engage connector account, role, web service token and OAuth client.
 *
 * Every method is idempotent. Secrets are returned to the caller (the CLI prints them once to
 * stdout for the operator); this class never logs, caches or stores them anywhere except where
 * Moodle itself keeps them (token and OAuth client tables).
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class provisioner {
    /** @var string Shortname of the connector role. */
    public const ROLE_SHORTNAME = 'engage_connector';

    /** @var string Username of the connector account. */
    public const USERNAME = 'engage_connector';

    /** @var string Shortname of the external service declared in db/services.php. */
    public const SERVICE_SHORTNAME = 'local_engage_connector';

    /** @var string OAuth client id registered in local_oauth2. */
    public const OAUTH_CLIENT_ID = 'engage';

    /** @var string OAuth scopes requested by Engage. */
    public const OAUTH_SCOPE = 'openid profile email';

    /**
     * Capabilities the connector role holds, proven necessary by the 7.0 spike on Moodle 4.5 and 5.3.
     *
     * moodle/course:enrolreview also satisfies viewparticipants. moodle/course:managegroups is
     * deliberately absent: the connector reads group membership from enrolled-user rows.
     */
    public const CAPABILITIES = [
        'webservice/rest:use',
        'moodle/course:view',
        'moodle/course:enrolreview',
        'moodle/user:viewdetails',
        'moodle/cohort:view',
        'moodle/site:accessallgroups',
    ];

    /** @var string Added only when the operator wants hidden courses synced. */
    public const HIDDEN_COURSES_CAPABILITY = 'moodle/course:viewhiddencourses';

    /** @var string[] Exact function list of the external service. */
    public const FUNCTIONS = [
        'core_course_get_courses_by_field',
        'core_enrol_get_enrolled_users',
        'core_cohort_search_cohorts',
        'core_cohort_get_cohorts',
        'core_cohort_get_cohort_members',
    ];

    /**
     * Enable web services and the REST protocol, keeping any other enabled protocol.
     */
    public static function ensure_webservices_enabled(): void {
        set_config('enablewebservices', 1);
        $protocols = array_filter(array_map('trim', explode(',', (string) get_config('core', 'webserviceprotocols'))));
        if (!in_array('rest', $protocols, true)) {
            $protocols[] = 'rest';
            set_config('webserviceprotocols', implode(',', $protocols));
        }
    }

    /**
     * Create the connector role if missing and make its system-level capabilities exactly the expected set.
     *
     * @param bool $hiddencourses Whether to also allow viewing hidden courses.
     * @return int The role id.
     */
    public static function ensure_role(bool $hiddencourses = false): int {
        global $DB;
        $role = $DB->get_record('role', ['shortname' => self::ROLE_SHORTNAME]);
        if (!$role) {
            $roleid = create_role(
                get_string('connectorrolename', 'local_engage'),
                self::ROLE_SHORTNAME,
                get_string('connectorroledescription', 'local_engage'),
                ''
            );
            $role = $DB->get_record('role', ['id' => $roleid], '*', MUST_EXIST);
        }
        set_role_contextlevels($role->id, [CONTEXT_SYSTEM]);

        $wanted = self::CAPABILITIES;
        if ($hiddencourses) {
            $wanted[] = self::HIDDEN_COURSES_CAPABILITY;
        }
        $systemcontext = \context_system::instance();
        $existing = $DB->get_records('role_capabilities', ['roleid' => $role->id, 'contextid' => $systemcontext->id]);
        foreach ($existing as $record) {
            if (!in_array($record->capability, $wanted, true)) {
                unassign_capability($record->capability, $role->id, $systemcontext->id);
            }
        }
        foreach ($wanted as $capability) {
            assign_capability($capability, CAP_ALLOW, $role->id, $systemcontext->id, true);
        }
        return (int) $role->id;
    }

    /**
     * Create the connector user if missing.
     *
     * The account uses the manual authentication plugin with a random password nobody knows,
     * because Moodle refuses web service tokens for accounts with the nologin plugin. An
     * existing account is re-activated but its password is never touched.
     *
     * @return int The user id.
     */
    public static function ensure_user(): int {
        global $CFG, $DB;
        $user = $DB->get_record('user', ['username' => self::USERNAME, 'mnethostid' => $CFG->mnet_localhost_id]);
        if ($user) {
            if ($user->deleted || $user->suspended || $user->auth !== 'manual') {
                $DB->update_record('user', (object) [
                    'id' => $user->id, 'deleted' => 0, 'suspended' => 0, 'auth' => 'manual',
                    'timemodified' => time(),
                ]);
            }
            return (int) $user->id;
        }
        $newuser = (object) [
            'username' => self::USERNAME,
            // Stored pre-hashed: nobody knows it, and it must not be subject to the password policy.
            'password' => hash_internal_user_password(random_string(40)),
            'firstname' => 'Engage',
            'lastname' => 'Connector',
            'email' => 'engage-connector@example.invalid',
            'auth' => 'manual',
            'confirmed' => 1,
            'emailstop' => 1,
            'mnethostid' => $CFG->mnet_localhost_id,
        ];
        if (class_exists(\core\user::class) && method_exists(\core\user::class, 'create_user')) {
            return (int) \core\user::create_user($newuser, false, false); // Moodle 5.3+.
        }
        require_once($CFG->dirroot . '/user/lib.php');
        return (int) user_create_user($newuser, false, false);
    }

    /**
     * Assign the connector role to the user at system level.
     *
     * @param int $roleid The role id.
     * @param int $userid The user id.
     */
    public static function ensure_role_assignment(int $roleid, int $userid): void {
        $systemcontext = \context_system::instance();
        if (!user_has_role_assignment($userid, $roleid, $systemcontext->id)) {
            role_assign($roleid, $userid, $systemcontext->id);
        }
    }

    /**
     * Return the external service row, making sure it has exactly the expected functions and is enabled.
     *
     * The service itself is declared in db/services.php; Moodle creates it on install and upgrade.
     *
     * @return \stdClass The external service record.
     */
    public static function ensure_service(): \stdClass {
        global $DB;
        $service = $DB->get_record('external_services', ['shortname' => self::SERVICE_SHORTNAME], '*', MUST_EXIST);
        $update = [];
        if (!$service->enabled) {
            $update['enabled'] = 1;
        }
        if (!$service->restrictedusers) {
            $update['restrictedusers'] = 1;
        }
        if ($update) {
            $update['id'] = $service->id;
            $DB->update_record('external_services', (object) $update);
            $service = $DB->get_record('external_services', ['id' => $service->id], '*', MUST_EXIST);
        }
        // Someone may have added functions through the admin UI; the list must be exact.
        $current = $DB->get_fieldset_select(
            'external_services_functions',
            'functionname',
            'externalserviceid = ?',
            [$service->id]
        );
        foreach (array_diff($current, self::FUNCTIONS) as $extra) {
            $DB->delete_records('external_services_functions', [
                'externalserviceid' => $service->id, 'functionname' => $extra,
            ]);
        }
        foreach (array_diff(self::FUNCTIONS, $current) as $missing) {
            $DB->insert_record('external_services_functions', [
                'externalserviceid' => $service->id, 'functionname' => $missing,
            ]);
        }
        return $service;
    }

    /**
     * Authorise the connector user on the restricted service.
     *
     * @param \stdClass $service The external service.
     * @param int $userid The user id.
     */
    public static function ensure_authorised_user(\stdClass $service, int $userid): void {
        global $CFG, $DB;
        require_once($CFG->dirroot . '/webservice/lib.php');
        if (!$DB->record_exists('external_services_users', ['externalserviceid' => $service->id, 'userid' => $userid])) {
            $webservice = new \webservice();
            $webservice->add_ws_authorised_user((object) ['externalserviceid' => $service->id, 'userid' => $userid]);
        }
    }

    /**
     * Whether an IP restriction string is a comma-separated list of addresses or CIDR ranges.
     *
     * @param string $restriction The candidate.
     * @return bool
     */
    public static function is_valid_ip_restriction(string $restriction): bool {
        if ($restriction === '') {
            return true;
        }
        foreach (explode(',', $restriction) as $entry) {
            if (!preg_match('#^[0-9a-fA-F:.]+(/\d{1,3})?$#', trim($entry))) {
                return false;
            }
        }
        return true;
    }

    /**
     * Replace the connector's permanent token with a new one.
     *
     * @param \stdClass $service The external service.
     * @param int $userid The connector user id.
     * @param string $iprestriction Optional comma-separated IP/CIDR list.
     * @return string The new token. Show it once and never store it.
     */
    public static function rotate_token(\stdClass $service, int $userid, string $iprestriction = ''): string {
        global $DB;
        if (!self::is_valid_ip_restriction($iprestriction)) {
            throw new \invalid_parameter_exception('ip restriction');
        }
        $DB->delete_records('external_tokens', ['userid' => $userid, 'externalserviceid' => $service->id]);
        return \core_external\util::generate_token(
            EXTERNAL_TOKEN_PERMANENT,
            $service,
            $userid,
            \context_system::instance(),
            0,
            trim($iprestriction),
            'Engage connector'
        );
    }

    /**
     * Whether the optional local_oauth2 plugin is installed with the table layout this code writes to.
     *
     * @return bool
     */
    public static function oauth_available(): bool {
        global $DB;
        if (\core_component::get_component_directory('local_oauth2') === null) {
            return false;
        }
        if (!$DB->get_manager()->table_exists('local_oauth2_client')) {
            return false;
        }
        $columns = array_keys($DB->get_columns('local_oauth2_client'));
        return !array_diff(['client_id', 'client_secret', 'redirect_uri', 'scope', 'require_pkce'], $columns);
    }

    /**
     * Create or update the Engage OAuth client in local_oauth2 and rotate its secret.
     *
     * local_oauth2 has no API for this (7.0 spike), so this writes its client table directly and
     * stores the secret the way the plugin itself does.
     *
     * @param string $redirecturi The Engage callback URL.
     * @return array{client_id: string, client_secret: string}|null Null when local_oauth2 is unavailable.
     */
    public static function provision_oauth_client(string $redirecturi): ?array {
        global $DB;
        if (!self::oauth_available()) {
            return null;
        }
        $secret = random_string(48);
        $existing = $DB->get_record('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID]);
        $record = (object) [
            'client_id' => self::OAUTH_CLIENT_ID,
            'client_secret' => $secret,
            'redirect_uri' => $redirecturi,
            'scope' => self::OAUTH_SCOPE,
            'require_pkce' => 1,
        ];
        if ($existing) {
            $record->id = $existing->id;
            $DB->update_record('local_oauth2_client', $record);
        } else {
            $DB->insert_record('local_oauth2_client', $record);
        }
        return ['client_id' => self::OAUTH_CLIENT_ID, 'client_secret' => $secret];
    }

    /**
     * Build the Engage OAuth callback URL for a login provider.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param string $providerid The Engage login provider UUID.
     * @return string
     */
    public static function oauth_redirect_uri(string $engageorigin, string $providerid): string {
        return $engageorigin . '/auth/callback/' . strtolower($providerid) . '/';
    }

    /**
     * Finish the configuration of the dynamically registered Engage LTI tool.
     *
     * Moodle's registration helper always creates the tool with the embedded launch container
     * and the "pre-configured" course visibility. Engage must open in a new window, and teachers
     * must see it in the activity chooser. With $activate the tool also moves out of the pending
     * state; leave that off to keep activation a manual administrator decision.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param bool $activate Also activate a pending tool.
     * @return int[] Ids of the LTI tool types that were matched.
     */
    public static function finalize_lti_types(string $engageorigin, bool $activate = false): array {
        global $CFG, $DB;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $matched = [];
        $types = $DB->get_records('lti_types', ['course' => get_site()->id, 'ltiversion' => LTI_VERSION_1P3]);
        foreach ($types as $type) {
            if (engage_config::normalise_origin(self::origin_of((string) $type->baseurl)) !== $engageorigin) {
                continue;
            }
            $matched[] = (int) $type->id;
            $config = $DB->get_record('lti_types_config', ['typeid' => $type->id, 'name' => 'launchcontainer']);
            if ($config) {
                $DB->set_field('lti_types_config', 'value', LTI_LAUNCH_CONTAINER_WINDOW, ['id' => $config->id]);
            } else {
                $DB->insert_record('lti_types_config', (object) [
                    'typeid' => $type->id, 'name' => 'launchcontainer', 'value' => LTI_LAUNCH_CONTAINER_WINDOW,
                ]);
            }
            $changes = ['id' => $type->id, 'coursevisible' => LTI_COURSEVISIBLE_ACTIVITYCHOOSER, 'timemodified' => time()];
            if ($activate && (int) $type->state === LTI_TOOL_STATE_PENDING) {
                $changes['state'] = LTI_TOOL_STATE_CONFIGURED;
            }
            $DB->update_record('lti_types', (object) $changes);
        }
        return $matched;
    }

    /**
     * The origin part of a URL, for comparing against the configured Engage origin.
     *
     * @param string $url An absolute URL.
     * @return string The URL reduced to scheme, host and optional port; empty if unparseable.
     */
    private static function origin_of(string $url): string {
        $parts = parse_url($url);
        if ($parts === false || empty($parts['scheme']) || empty($parts['host'])) {
            return '';
        }
        return $parts['scheme'] . '://' . $parts['host'] . (isset($parts['port']) ? ':' . $parts['port'] : '');
    }

    /**
     * Run the whole provisioning sequence.
     *
     * @param array $options Keys: ipRestriction (string), hiddenCourses (bool), oauth (bool),
     *                       engageOrigin (string), providerId (string).
     * @return array The operator-facing result: connector, login_provider and notes.
     */
    public static function provision(array $options = []): array {
        global $CFG;
        $notes = [];
        self::ensure_webservices_enabled();
        $roleid = self::ensure_role(!empty($options['hiddenCourses']));
        $userid = self::ensure_user();
        self::ensure_role_assignment($roleid, $userid);
        $service = self::ensure_service();
        self::ensure_authorised_user($service, $userid);
        $token = self::rotate_token($service, $userid, (string) ($options['ipRestriction'] ?? ''));

        $loginprovider = null;
        if (!empty($options['oauth'])) {
            $loginprovider = self::provision_oauth_client(
                self::oauth_redirect_uri((string) $options['engageOrigin'], (string) $options['providerId'])
            );
            if ($loginprovider === null) {
                $notes[] = get_string('oauthmanualsteps', 'local_engage', self::oauth_redirect_uri(
                    (string) $options['engageOrigin'],
                    (string) $options['providerId']
                ));
            }
        }
        return [
            'connector' => ['base_url' => $CFG->wwwroot, 'token' => $token],
            'login_provider' => $loginprovider,
            'notes' => $notes,
        ];
    }
}
