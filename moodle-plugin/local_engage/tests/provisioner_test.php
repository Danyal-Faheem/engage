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

#[\PHPUnit\Framework\Attributes\CoversClass(provisioner::class)]
/**
 * Tests for connector provisioning.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\provisioner
 */
final class provisioner_test extends \advanced_testcase {
    /**
     * Capability names the connector role holds at system level.
     *
     * @return string[] Sorted capability names.
     */
    private function role_capabilities(): array {
        global $DB;
        $role = $DB->get_record('role', ['shortname' => provisioner::ROLE_SHORTNAME], '*', MUST_EXIST);
        $names = $DB->get_fieldset_select(
            'role_capabilities',
            'capability',
            'roleid = ? AND contextid = ? AND permission = ?',
            [$role->id, \context_system::instance()->id, CAP_ALLOW]
        );
        sort($names);
        return $names;
    }

    /**
     * The role holds exactly the expected capabilities, never managegroups, and no stray ones.
     */
    public function test_role_capabilities_are_exact(): void {
        $this->resetAfterTest();
        provisioner::provision();
        $expected = provisioner::CAPABILITIES;
        sort($expected);
        $this->assertSame($expected, $this->role_capabilities());
        $this->assertNotContains('moodle/course:managegroups', $this->role_capabilities());

        // A capability added by hand is removed on the next run.
        $roleid = provisioner::ensure_role();
        assign_capability('moodle/course:managegroups', CAP_ALLOW, $roleid, \context_system::instance()->id, true);
        $this->assertContains('moodle/course:managegroups', $this->role_capabilities());
        provisioner::ensure_role();
        $this->assertSame($expected, $this->role_capabilities());

        // The hidden courses capability is opt-in and reversible.
        provisioner::ensure_role(true);
        $this->assertContains(provisioner::HIDDEN_COURSES_CAPABILITY, $this->role_capabilities());
        provisioner::ensure_role(false);
        $this->assertSame($expected, $this->role_capabilities());
    }

    /**
     * Running provisioning twice changes nothing but the token.
     */
    public function test_provision_is_idempotent_and_rotates_the_token(): void {
        global $DB;
        $this->resetAfterTest();
        $first = provisioner::provision();
        $second = provisioner::provision();

        $this->assertNotSame($first['connector']['token'], $second['connector']['token']);
        $this->assertSame(1, $DB->count_records('role', ['shortname' => provisioner::ROLE_SHORTNAME]));
        $this->assertSame(1, $DB->count_records('user', ['username' => provisioner::USERNAME]));

        $user = $DB->get_record('user', ['username' => provisioner::USERNAME], '*', MUST_EXIST);
        $service = $DB->get_record('external_services', ['shortname' => provisioner::SERVICE_SHORTNAME], '*', MUST_EXIST);
        $this->assertSame(provisioner::AUTH, $user->auth);
        $this->assertSame(
            1,
            $DB->count_records('external_services_users', ['externalserviceid' => $service->id, 'userid' => $user->id])
        );
        $this->assertSame(1, $DB->count_records('external_tokens', ['userid' => $user->id]));
        $this->assertFalse($DB->record_exists('external_tokens', ['token' => $first['connector']['token']]));
        $this->assertTrue($DB->record_exists('external_tokens', ['token' => $second['connector']['token']]));
        $this->assertTrue(user_has_role_assignment(
            $user->id,
            $DB->get_field('role', 'id', ['shortname' => provisioner::ROLE_SHORTNAME]),
            \context_system::instance()->id
        ));
    }

    /**
     * Provisioning leaves the account password alone on later runs.
     */
    public function test_existing_user_password_is_untouched(): void {
        global $DB;
        $this->resetAfterTest();
        provisioner::provision();
        $before = $DB->get_field('user', 'password', ['username' => provisioner::USERNAME]);
        $DB->set_field('user', 'suspended', 1, ['username' => provisioner::USERNAME]);
        provisioner::provision();
        $this->assertSame($before, $DB->get_field('user', 'password', ['username' => provisioner::USERNAME]));
        $this->assertSame(0, (int) $DB->get_field('user', 'suspended', ['username' => provisioner::USERNAME]));
    }

    /**
     * The connector account uses manual auth (webservice auth fails on 5.3) and is marked.
     */
    public function test_connector_user_is_manual_auth_and_marked(): void {
        global $DB;
        $this->resetAfterTest();
        provisioner::provision();
        $user = $DB->get_record('user', ['username' => provisioner::USERNAME], '*', MUST_EXIST);
        $this->assertSame('manual', $user->auth);
        $this->assertEquals(1, get_user_preferences(provisioner::MARKER_PREFERENCE, null, $user->id));
    }

    /**
     * An account with the connector username that the plugin did not create is refused.
     */
    public function test_unmarked_existing_user_is_refused(): void {
        global $DB;
        $this->resetAfterTest();
        $squatter = $this->getDataGenerator()->create_user(['username' => provisioner::USERNAME]);
        $before = $DB->get_field('user', 'password', ['id' => $squatter->id]);
        try {
            provisioner::provision();
            $this->fail('An unmarked account must be refused.');
        } catch (\moodle_exception $exception) {
            $this->assertSame('connectoruserexists', $exception->errorcode);
        }
        $role = $DB->get_record('role', ['shortname' => provisioner::ROLE_SHORTNAME]);
        $this->assertFalse($role && user_has_role_assignment($squatter->id, $role->id, \context_system::instance()->id));
        $this->assertSame($before, $DB->get_field('user', 'password', ['id' => $squatter->id]));
        $this->assertSame(0, $DB->count_records('external_tokens', ['userid' => $squatter->id]));
    }

    /**
     * Adoption replaces the password, marks the account, and refuses accounts with other roles.
     */
    public function test_adopting_an_existing_user(): void {
        global $DB;
        $this->resetAfterTest();
        $squatter = $this->getDataGenerator()->create_user(['username' => provisioner::USERNAME]);
        $before = $DB->get_field('user', 'password', ['id' => $squatter->id]);
        provisioner::provision(['adoptExisting' => true]);
        $user = $DB->get_record('user', ['id' => $squatter->id], '*', MUST_EXIST);
        $this->assertSame('manual', $user->auth);
        $this->assertNotSame($before, $user->password);
        $this->assertEquals(1, get_user_preferences(provisioner::MARKER_PREFERENCE, null, $user->id));
    }

    /**
     * An unmarked account holding an unrelated role cannot be adopted.
     */
    public function test_adoption_refuses_a_user_with_other_roles(): void {
        $this->resetAfterTest();
        $squatter = $this->getDataGenerator()->create_user(['username' => provisioner::USERNAME]);
        $managerrole = get_archetype_roles('manager');
        role_assign(reset($managerrole)->id, $squatter->id, \context_system::instance()->id);
        try {
            provisioner::provision(['adoptExisting' => true]);
            $this->fail('An account with other roles must not be adopted.');
        } catch (\moodle_exception $exception) {
            $this->assertSame('connectoruserhasroles', $exception->errorcode);
        }
    }

    /**
     * Provisioning warns about a missing IP restriction and about token rotation.
     */
    public function test_notes_warn_about_ip_restriction_and_rotation(): void {
        $this->resetAfterTest();
        $result = provisioner::provision();
        $this->assertStringContainsString('no IP restriction', implode("\n", $result['notes']));
        $this->assertStringContainsString('replaced the previous', implode("\n", $result['notes']));
        $restricted = provisioner::provision(['ipRestriction' => '203.0.113.7']);
        $this->assertStringNotContainsString('no IP restriction', implode("\n", $restricted['notes']));
    }

    /**
     * The service has exactly the functions in db/services.php and extra functions are removed.
     */
    public function test_service_functions_are_exact(): void {
        global $CFG, $DB;
        $this->resetAfterTest();
        $services = [];
        require($CFG->dirroot . '/local/engage/db/services.php');
        $declared = $services['Engage connector (local_engage)']['functions'];
        sort($declared);
        $constant = provisioner::FUNCTIONS;
        sort($constant);
        $this->assertSame($declared, $constant);
        $this->assertNotContains('core_group_get_course_groups', $declared);
        $this->assertNotContains('core_cohort_get_cohorts', $declared);
        $this->assertCount(4, $declared);

        $service = $DB->get_record('external_services', ['shortname' => provisioner::SERVICE_SHORTNAME], '*', MUST_EXIST);
        $this->assertEquals(1, $service->restrictedusers);
        $this->assertEquals(1, $service->enabled);
        $DB->insert_record('external_services_functions', [
            'externalserviceid' => $service->id, 'functionname' => 'core_group_get_course_groups',
        ]);
        $DB->set_field('external_services', 'enabled', 0, ['id' => $service->id]);
        provisioner::provision();
        $names = $DB->get_fieldset_select('external_services_functions', 'functionname', 'externalserviceid = ?', [$service->id]);
        sort($names);
        $this->assertSame($declared, $names);
        $this->assertEquals(1, $DB->get_field('external_services', 'enabled', ['id' => $service->id]));
    }

    /**
     * The IP restriction is stored on the token and invalid values are refused.
     */
    public function test_ip_restriction(): void {
        global $DB;
        $this->resetAfterTest();
        $result = provisioner::provision(['ipRestriction' => '203.0.113.7,198.51.100.0/24']);
        $this->assertSame(
            '203.0.113.7,198.51.100.0/24',
            $DB->get_field('external_tokens', 'iprestriction', ['token' => $result['connector']['token']])
        );
        $this->assertFalse(provisioner::is_valid_ip_restriction('203.0.113.7; drop'));
        $this->assertTrue(provisioner::is_valid_ip_restriction(''));
        $this->expectException(\invalid_parameter_exception::class);
        provisioner::provision(['ipRestriction' => 'not an ip']);
    }

    /**
     * Web services and the REST protocol are enabled without dropping other protocols.
     */
    public function test_webservices_enabled_keeping_other_protocols(): void {
        $this->resetAfterTest();
        set_config('enablewebservices', 0);
        set_config('webserviceprotocols', 'soap');
        provisioner::ensure_webservices_enabled();
        $this->assertEquals(1, get_config('core', 'enablewebservices'));
        $this->assertSame('soap,rest', get_config('core', 'webserviceprotocols'));
        provisioner::ensure_webservices_enabled();
        $this->assertSame('soap,rest', get_config('core', 'webserviceprotocols'));
    }

    /**
     * Only tools registered from the Engage origin are finalised, compared by origin.
     */
    public function test_finalize_lti_types_matches_by_origin(): void {
        global $CFG, $DB;
        $this->resetAfterTest();
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $make = function (string $baseurl) use ($DB): int {
            $id = $DB->insert_record('lti_types', (object) [
                'name' => 'T', 'baseurl' => $baseurl, 'tooldomain' => 'x', 'state' => LTI_TOOL_STATE_PENDING,
                'course' => get_site()->id, 'coursevisible' => LTI_COURSEVISIBLE_PRECONFIGURED,
                'ltiversion' => LTI_VERSION_1P3, 'createdby' => 2, 'timecreated' => time(), 'timemodified' => time(),
            ]);
            $DB->insert_record('lti_types_config', (object) [
                'typeid' => $id, 'name' => 'launchcontainer', 'value' => LTI_LAUNCH_CONTAINER_EMBED_NO_BLOCKS,
            ]);
            return $id;
        };
        $engage = $make('https://engage.example.edu/lti/launch/');
        $lookalike = $make('https://engage.example.edu.attacker.io/lti/launch/');

        $this->assertSame([$engage], provisioner::finalize_lti_types('https://engage.example.edu'));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_WINDOW,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $engage, 'name' => 'launchcontainer'])
        );
        $this->assertEquals(LTI_COURSEVISIBLE_ACTIVITYCHOOSER, $DB->get_field('lti_types', 'coursevisible', ['id' => $engage]));
        // Activation is opt-in.
        $this->assertEquals(LTI_TOOL_STATE_PENDING, $DB->get_field('lti_types', 'state', ['id' => $engage]));
        $this->assertEquals(LTI_COURSEVISIBLE_PRECONFIGURED, $DB->get_field('lti_types', 'coursevisible', ['id' => $lookalike]));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_EMBED_NO_BLOCKS,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $lookalike, 'name' => 'launchcontainer'])
        );

        // Idempotent, and --activate moves the tool out of pending.
        $this->assertSame([$engage], provisioner::finalize_lti_types('https://engage.example.edu', true));
        $this->assertEquals(LTI_TOOL_STATE_CONFIGURED, $DB->get_field('lti_types', 'state', ['id' => $engage]));
        $this->assertSame([], provisioner::finalize_lti_types('https://nobody.example.edu'));
    }

    /**
     * The OAuth client is created with PKCE and a rotated secret when local_oauth2 is present, and reported otherwise.
     */
    public function test_oauth_client(): void {
        global $DB;
        $this->resetAfterTest();
        $uri = provisioner::oauth_redirect_uri('https://engage.example.edu', '0F8FAD5B-D9CB-469F-A165-70867728950E');
        $this->assertSame('https://engage.example.edu/auth/callback/0f8fad5b-d9cb-469f-a165-70867728950e/', $uri);

        $options = ['oauth' => true, 'engageOrigin' => 'https://engage.example.edu',
            'providerId' => '0f8fad5b-d9cb-469f-a165-70867728950e'];
        $first = provisioner::provision($options);
        if (!provisioner::oauth_available()) {
            $this->assertNull($first['login_provider']);
            $this->assertNotEmpty($first['notes']);
            $this->assertContains(get_string('oauthmanualsteps', 'local_engage', $uri), $first['notes']);
            return;
        }
        $second = provisioner::provision($options);
        $this->assertSame('engage', $second['login_provider']['client_id']);
        $this->assertNotSame($first['login_provider']['client_secret'], $second['login_provider']['client_secret']);
        $rows = $DB->get_records('local_oauth2_client', ['client_id' => 'engage']);
        $this->assertCount(1, $rows);
        $row = reset($rows);
        $this->assertEquals(1, $row->require_pkce);
        $this->assertSame($uri, $row->redirect_uri);
        $this->assertSame('openid profile email', $row->scope);
    }
}
