<?php
// This file is part of Moodle - https://moodle.org/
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
// along with Moodle.  If not, see <https://www.gnu.org/licenses/>.

namespace local_engage;

/**
 * Creates and maintains the Engage connector account, role, external service and web service token.
 *
 * Every method is idempotent. Secrets are returned to the caller (the CLI prints them once to
 * stdout for the operator); this class never logs, caches or stores them anywhere except where
 * Moodle itself keeps them (external_tokens table).
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class provisioner {
    /** @var string Shortname of the connector role. */
    public const ROLE_SHORTNAME = 'engage_connector';

    /** @var string Username of the connector account. */
    public const USERNAME = 'engage_connector';

    /** @var string Authentication plugin of the connector account (see ensure_user() for why not webservice). */
    public const AUTH = 'manual';

    /** @var string User preference marking the connector account as created by this plugin. */
    public const MARKER_PREFERENCE = 'local_engage_connector_account';

    /** @var string Shortname of the external service declared in db/services.php. */
    public const SERVICE_SHORTNAME = 'local_engage_connector';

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
        'core_cohort_get_cohort_members',
    ];

    /**
     * Whether an IP restriction string is a comma-separated list of addresses or CIDR ranges.
     *
     * @param string $restriction The candidate.
     * @return bool
     */
    public static function is_valid_ip_restriction(string $restriction): bool {
        return $restriction === ''
            || (bool) preg_match('#\A\s*[0-9a-fA-F:.]+(/\d{1,3})?(\s*,\s*[0-9a-fA-F:.]+(/\d{1,3})?)*\s*\z#', $restriction);
    }

    /**
     * Create a new permanent token for the connector without deleting existing tokens.
     *
     * @param \stdClass $service The external service.
     * @param int $userid The connector user id.
     * @param string $iprestriction Optional comma-separated IP/CIDR list.
     * @return string The new token. Show it once and never store it.
     * @throws \invalid_parameter_exception When the IP restriction is malformed.
     */
    public static function create_token(\stdClass $service, int $userid, string $iprestriction = ''): string {
        if (!self::is_valid_ip_restriction($iprestriction)) {
            throw new \invalid_parameter_exception('ip restriction');
        }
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
     * Revoke all connector tokens for the service and user except the specified one.
     *
     * @param \stdClass $service The external service.
     * @param int $userid The connector user id.
     * @param string $keeptoken The token value to keep.
     * @return int The number of tokens removed.
     */
    public static function revoke_other_tokens(\stdClass $service, int $userid, string $keeptoken): int {
        global $DB;
        $select = 'userid = :userid AND externalserviceid = :serviceid AND token <> :token';
        $params = ['userid' => $userid, 'serviceid' => $service->id, 'token' => $keeptoken];
        $count = (int) $DB->count_records_select('external_tokens', $select, $params);
        $DB->delete_records_select('external_tokens', $select, $params);
        return $count;
    }

    /**
     * Delete a specific token row by its token value.
     *
     * @param string $token The exact token value to delete.
     */
    public static function revoke_token_value(string $token): void {
        global $DB;
        $DB->delete_records('external_tokens', ['token' => $token]);
    }

    /**
     * Read the connector's newest permanent web service token from Moodle's token table.
     *
     * @return string|null The token, or null when none exists.
     */
    public static function get_token(): ?string {
        global $DB;
        $userid = self::get_connector_userid();
        $service = $DB->get_record('external_services', ['shortname' => self::SERVICE_SHORTNAME]);
        if ($userid === null || !$service) {
            return null;
        }
        $records = $DB->get_records(
            'external_tokens',
            ['userid' => $userid, 'externalserviceid' => $service->id, 'tokentype' => EXTERNAL_TOKEN_PERMANENT],
            'id DESC',
            'id, token',
            0,
            1
        );
        $record = reset($records);
        return !empty($record->token) ? (string) $record->token : null;
    }

    /**
     * Delete the connector's web service token(s).
     *
     * @return int The number of tokens removed.
     */
    public static function revoke_token(): int {
        global $DB;
        $userid = self::get_connector_userid();
        $service = $DB->get_record('external_services', ['shortname' => self::SERVICE_SHORTNAME]);
        if ($userid === null || !$service) {
            return 0;
        }
        $params = ['userid' => $userid, 'externalserviceid' => $service->id];
        $count = $DB->count_records('external_tokens', $params);
        $DB->delete_records('external_tokens', $params);
        return $count;
    }

    /**
     * Ensure web services, the connector role, user, role assignment, external service and user authorisation.
     *
     * @param array $options Keys: hiddenCourses (bool), adoptExisting (bool).
     * @return array{service: \stdClass, userid: int} The external service record and connector user id.
     */
    public static function ensure_connector_setup(array $options = []): array {
        global $CFG, $DB;
        set_config('enablewebservices', 1);
        $protocols = array_filter(array_map('trim', explode(',', (string) get_config('core', 'webserviceprotocols'))));
        if (!in_array('rest', $protocols, true)) {
            $protocols[] = 'rest';
            set_config('webserviceprotocols', implode(',', $protocols));
        }

        $capabilities = self::CAPABILITIES;
        if (!empty($options['hiddenCourses'])) {
            $capabilities[] = self::HIDDEN_COURSES_CAPABILITY;
        }
        $roleid = self::ensure_role($capabilities);
        $userid = !empty($options['adoptExisting']) ? self::adopt_existing_user() : self::ensure_user();
        $systemcontext = \context_system::instance();
        if (!user_has_role_assignment($userid, $roleid, $systemcontext->id)) {
            role_assign($roleid, $userid, $systemcontext->id);
        }

        $service = self::ensure_service();
        require_once($CFG->dirroot . '/webservice/lib.php');
        if (!$DB->record_exists('external_services_users', ['externalserviceid' => $service->id, 'userid' => $userid])) {
            $webservice = new \webservice();
            $webservice->add_ws_authorised_user((object) ['externalserviceid' => $service->id, 'userid' => $userid]);
        }
        return ['service' => $service, 'userid' => $userid];
    }

    /**
     * Run the whole provisioning sequence.
     *
     * @param array $options Keys: ipRestriction (string), hiddenCourses (bool), oauth (bool),
     *                       engageOrigin (string), providerId (string), adoptExisting (bool).
     * @return array The operator-facing result: connector, login_provider and notes.
     */
    public static function provision(array $options = []): array {
        global $CFG;
        $notes = [];
        $setup = self::ensure_connector_setup($options);
        $iprestriction = (string) ($options['ipRestriction'] ?? '');
        $token = self::create_token($setup['service'], $setup['userid'], $iprestriction);
        self::revoke_other_tokens($setup['service'], $setup['userid'], $token);
        if (trim($iprestriction) === '') {
            $notes[] = get_string('noiprestrictionwarning', 'local_engage');
        }
        $notes[] = get_string('rotationwarning', 'local_engage', !empty($options['oauth']) ? ' and the OAuth client secret' : '');

        $loginprovider = null;
        if (!empty($options['oauth'])) {
            $redirecturi = oauth_client_manager::redirect_uri(
                (string) ($options['engageOrigin'] ?? ''),
                (string) ($options['providerId'] ?? '')
            );
            $loginprovider = oauth_client_manager::provision_client($redirecturi);
            if ($loginprovider === null) {
                $notes[] = get_string('oauthmanualsteps', 'local_engage', $redirecturi);
            }
        }
        return [
            'connector' => ['base_url' => $CFG->wwwroot, 'token' => $token],
            'login_provider' => $loginprovider,
            'notes' => $notes,
        ];
    }

    /**
     * Create the connector role if missing and make its system-level capabilities exactly the given set.
     *
     * @param string[] $capabilities The exact capabilities to allow at system level.
     * @return int The role id.
     */
    private static function ensure_role(array $capabilities): int {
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

        $systemcontext = \context_system::instance();
        $existing = $DB->get_fieldset_select(
            'role_capabilities',
            'capability',
            'roleid = ? AND contextid = ?',
            [$role->id, $systemcontext->id]
        );
        foreach (array_diff($existing, $capabilities) as $extra) {
            unassign_capability($extra, $role->id, $systemcontext->id);
        }
        foreach ($capabilities as $capability) {
            assign_capability($capability, CAP_ALLOW, $role->id, $systemcontext->id, true);
        }
        return (int) $role->id;
    }

    /**
     * Create the connector user if missing, or re-activate the one this plugin created.
     *
     * The account uses the manual authentication plugin with a random password nobody knows.
     * Moodle refuses web service tokens for the nologin plugin. The "webservice" plugin, which
     * would also refuse interactive logins, works with tokens on 4.5 only: on 5.3 the token is
     * refused (wsaccessusernologin) unless the administrator has enabled that plugin site-wide,
     * and the provisioning command should not change the site's authentication settings.
     *
     * The plugin marks the account it creates with a user preference. An account with the same
     * username that the plugin did not create is refused, because on a site with self-registration
     * a stranger could have claimed the name and would inherit the connector role.
     *
     * @return int The user id.
     * @throws \moodle_exception When an unmarked account exists.
     */
    private static function ensure_user(): int {
        global $CFG, $DB;
        $user = $DB->get_record('user', ['username' => self::USERNAME, 'mnethostid' => $CFG->mnet_localhost_id]);
        if (!$user) {
            return self::create_connector_user();
        }
        if (!get_user_preferences(self::MARKER_PREFERENCE, null, $user->id)) {
            throw new \moodle_exception('connectoruserexists', 'local_engage');
        }
        if ([(int) $user->deleted, (int) $user->suspended, $user->auth] !== [0, 0, self::AUTH]) {
            $DB->update_record('user', (object) [
                'id' => $user->id,
                'deleted' => 0,
                'suspended' => 0,
                'auth' => self::AUTH,
                'timemodified' => time(),
            ]);
        }
        return (int) $user->id;
    }

    /**
     * Create the connector user if missing, re-activate a marked user, or adopt an unmarked one.
     *
     * Adoption replaces the existing account's password, requires that it hold no other role
     * assignment, and marks it with the plugin's user preference.
     *
     * @return int The user id.
     * @throws \moodle_exception When an unmarked account holds other role assignments.
     */
    private static function adopt_existing_user(): int {
        global $CFG, $DB;
        $user = $DB->get_record('user', ['username' => self::USERNAME, 'mnethostid' => $CFG->mnet_localhost_id]);
        if (!$user || get_user_preferences(self::MARKER_PREFERENCE, null, $user->id)) {
            return self::ensure_user();
        }
        $systemcontext = \context_system::instance();
        $others = $DB->count_records_select(
            'role_assignments',
            'userid = :userid AND NOT (roleid = :roleid AND contextid = :contextid)',
            [
                'userid' => (int) $user->id,
                'roleid' => (int) $DB->get_field('role', 'id', ['shortname' => self::ROLE_SHORTNAME]),
                'contextid' => $systemcontext->id,
            ]
        );
        if ($others > 0) {
            throw new \moodle_exception('connectoruserhasroles', 'local_engage');
        }
        $DB->update_record('user', (object) [
            'id' => (int) $user->id,
            'deleted' => 0,
            'suspended' => 0,
            'auth' => self::AUTH,
            'password' => hash_internal_user_password(random_string(40)),
            'timemodified' => time(),
        ]);
        set_user_preference(self::MARKER_PREFERENCE, 1, (int) $user->id);
        return (int) $user->id;
    }

    /**
     * Create and mark a fresh connector user account.
     *
     * @return int The new user id.
     */
    private static function create_connector_user(): int {
        global $CFG;
        $newuser = (object) [
            'username' => self::USERNAME,
            // Stored pre-hashed: nobody knows it, and it must not be subject to the password policy.
            'password' => hash_internal_user_password(random_string(40)),
            'firstname' => 'Engage',
            'lastname' => 'Connector',
            'email' => 'engage-connector@example.invalid',
            'auth' => self::AUTH,
            'confirmed' => 1,
            'emailstop' => 1,
            'mnethostid' => $CFG->mnet_localhost_id,
        ];
        if (method_exists(\core\user::class, 'create_user')) {
            $userid = (int) \core\user::create_user($newuser, false, false); // Moodle 5.3+.
        } else {
            require_once($CFG->dirroot . '/user/lib.php');
            $userid = (int) user_create_user($newuser, false, false);
        }
        set_user_preference(self::MARKER_PREFERENCE, 1, $userid);
        return $userid;
    }

    /**
     * Return the external service row, making sure it has exactly the expected functions and is enabled.
     *
     * The service itself is declared in db/services.php; Moodle creates it on install and upgrade.
     *
     * @return \stdClass The external service record.
     */
    private static function ensure_service(): \stdClass {
        global $DB;
        $service = $DB->get_record('external_services', ['shortname' => self::SERVICE_SHORTNAME], '*', MUST_EXIST);
        if ([(int) $service->enabled, (int) $service->restrictedusers] !== [1, 1]) {
            $DB->update_record('external_services', (object) [
                'id' => $service->id,
                'enabled' => 1,
                'restrictedusers' => 1,
            ]);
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
                'externalserviceid' => $service->id,
                'functionname' => $extra,
            ]);
        }
        foreach (array_diff(self::FUNCTIONS, $current) as $missing) {
            $DB->insert_record('external_services_functions', [
                'externalserviceid' => $service->id,
                'functionname' => $missing,
            ]);
        }
        return $service;
    }

    /**
     * The id of the connector account, if it exists.
     *
     * @return int|null The user id, or null.
     */
    private static function get_connector_userid(): ?int {
        global $CFG, $DB;
        return (int) $DB->get_field('user', 'id', [
            'username' => self::USERNAME,
            'mnethostid' => $CFG->mnet_localhost_id,
            'deleted' => 0,
        ]) ?: null;
    }
}
