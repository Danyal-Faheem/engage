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

#[\PHPUnit\Framework\Attributes\CoversClass(connect_wizard::class)]
#[\PHPUnit\Framework\Attributes\CoversClass(\local_engage\task\retry_push::class)]
/**
 * Tests for the connect wizard state machine, with the HTTP layer faked.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\connect_wizard
 * @covers     \local_engage\task\retry_push
 */
final class connect_wizard_test extends \advanced_testcase {
    /**
     * Load the fake HTTP transport.
     */
    public static function setUpBeforeClass(): void {
        parent::setUpBeforeClass();
        require_once(__DIR__ . '/fixtures/fake_http_transport.php');
    }

    /** @var string The Engage origin used by the tests. */
    private const ORIGIN = 'https://engage.example.edu';

    /** @var string A syntactically valid invite for that origin. */
    private const INVITE = 'https://engage.example.edu/lti/register/abcdefghijklmnopqrstuvwx/';

    /**
     * Register an Engage tool the way Moodle's Dynamic Registration leaves it.
     *
     * @return int The lti_types id.
     */
    private function register_tool(): int {
        global $CFG, $DB;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        return (int) $DB->insert_record('lti_types', (object) [
            'name' => 'Engage', 'baseurl' => self::ORIGIN . '/lti/launch/', 'tooldomain' => 'engage.example.edu',
            'state' => LTI_TOOL_STATE_PENDING, 'course' => get_site()->id,
            'coursevisible' => LTI_COURSEVISIBLE_PRECONFIGURED, 'ltiversion' => LTI_VERSION_1P3,
            'clientid' => 'client-xyz', 'createdby' => 2, 'timecreated' => time(), 'timemodified' => time(),
        ]);
    }

    /**
     * Fake responses.
     *
     * @param string $kind "connected", "pending" or "error".
     * @return array
     */
    private static function response(string $kind): array {
        return match ($kind) {
            'connected' => ['status' => 200, 'body' => json_encode([
                'status' => 'connected', 'connector_id' => '3', 'login_provider_id' => null,
            ])],
            'pending' => ['status' => 409, 'body' => json_encode(['error' => 'pending_approval', 'detail' => 'wait'])],
            default => ['status' => 401, 'body' => json_encode(['error' => 'bad_signature', 'detail' => 'nope'])],
        };
    }

    /**
     * Build a wizard whose pusher uses a fake transport.
     *
     * @param array $responses The queued responses.
     * @return array{0: connect_wizard, 1: http_transport}
     */
    private function wizard(array $responses): array {
        $transport = new tests\fixtures\fake_http_transport($responses);
        return [new connect_wizard(new pusher($transport)), $transport];
    }

    /**
     * Without an address or a tool the wizard is not configured; with a tool it is ready.
     */
    public function test_state_not_configured_then_ready(): void {
        $this->resetAfterTest();
        [$wizard] = $this->wizard([self::response('connected')]);
        $this->assertSame(connect_wizard::STATE_NOT_CONFIGURED, $wizard->get_state());

        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->assertSame(connect_wizard::STATE_NOT_CONFIGURED, $wizard->get_state());
        $this->register_tool();
        $this->assertSame(connect_wizard::STATE_READY, $wizard->get_state());
    }

    /**
     * A rejected invite changes nothing; a valid one stores the origin and starts the registration.
     */
    public function test_start_registration(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        [$wizard] = $this->wizard([self::response('connected')]);

        $this->assertSame('invalidinvite', $wizard->start_registration('https://engage.example.edu/nope/'));
        $this->assertSame(connect_wizard::STATE_NOT_CONFIGURED, $wizard->get_state());
        $this->assertEmpty(get_config('local_engage', 'baseurl'));

        $this->assertNull($wizard->start_registration(self::INVITE));
        $this->assertSame(self::ORIGIN, get_config('local_engage', 'baseurl'));
        $this->assertSame(connect_wizard::STATE_REGISTRATION_STARTED, $wizard->get_state());
        // The single-use invite is not stored anywhere.
        $this->assertStringNotContainsString('abcdefghijklmnopqrstuvwx', json_encode(get_config('local_engage')));

        // Once the tool exists the state moves on by itself.
        $this->register_tool();
        $this->assertSame(connect_wizard::STATE_READY, $wizard->get_state());

        // An invite for another origin is refused once an origin is configured.
        $this->assertSame(
            'invitehostmismatch',
            $wizard->start_registration('https://other.example.edu/lti/register/abcdefghijklmnopqrstuvwx/')
        );
    }

    /**
     * Finish setup activates the tool, provisions, pushes, and never stores the token in config.
     */
    public function test_finish_setup_connected(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $typeid = $this->register_tool();
        [$wizard, $transport] = $this->wizard([self::response('connected')]);

        $result = $wizard->finish_setup('203.0.113.7');

        $this->assertTrue($result->is_success());
        $this->assertSame(connect_wizard::STATE_CONNECTED, $wizard->get_state());
        $this->assertEquals(LTI_TOOL_STATE_CONFIGURED, $DB->get_field('lti_types', 'state', ['id' => $typeid]));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_WINDOW,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $typeid, 'name' => 'launchcontainer'])
        );
        $this->assertEquals(LTI_COURSEVISIBLE_ACTIVITYCHOOSER, $DB->get_field('lti_types', 'coursevisible', ['id' => $typeid]));

        $token = provisioner::get_token();
        $this->assertNotEmpty($token);
        $sent = json_decode($transport->requests[0]['body'], true);
        $this->assertSame($token, $sent['ws_token']);
        if (provisioner::oauth_available()) {
            // The OAuth client is created with the push and its secret is sent, never stored.
            $this->assertSame('engage', $sent['oauth']['client_id']);
            $this->assertStringNotContainsString($sent['oauth']['client_secret'], json_encode(get_config('local_engage')));
        } else {
            $this->assertArrayNotHasKey('oauth', $sent);
        }
        [, $claims] = tests\fixtures\fake_http_transport::decode_assertion($transport->requests[0]['headers']);
        $this->assertSame('client-xyz', $claims['aud']);
        $this->assertSame(
            '203.0.113.7',
            $DB->get_field('external_tokens', 'iprestriction', ['token' => $token])
        );

        // No plugin config value holds the token.
        $this->assertStringNotContainsString($token, json_encode(get_config('local_engage')));
        $this->assertNull($wizard->get_last_error());
    }

    /**
     * Before approval the wizard waits; a retry connects without rotating the token.
     */
    public function test_waiting_for_approval_then_retry(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard, $transport] = $this->wizard([self::response('pending'), self::response('connected')]);

        $first = $wizard->finish_setup();
        $this->assertTrue($first->is_pending());
        $this->assertSame(connect_wizard::STATE_WAITING_APPROVAL, $wizard->get_state());
        $token = provisioner::get_token();

        $second = $wizard->retry_push();
        $this->assertTrue($second->is_success());
        $this->assertSame(connect_wizard::STATE_CONNECTED, $wizard->get_state());
        $this->assertSame($token, provisioner::get_token());
        $this->assertSame($token, json_decode($transport->requests[1]['body'], true)['ws_token']);
        $this->assertNotEmpty(get_config('local_engage', 'lastpush'));
    }

    /**
     * The scheduled task runs without a user and only retries while waiting for approval.
     */
    public function test_retry_task_does_nothing_unless_waiting(): void {
        $this->resetAfterTest();
        $this->setUser(null);
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        $task = new \local_engage\task\retry_push();
        $this->assertNotEmpty($task->get_name());

        // Ready, connected and error states: nothing is sent, nothing changes.
        foreach ([null, connect_wizard::STATE_CONNECTED, connect_wizard::STATE_ERROR] as $stored) {
            set_config('wizardstate', $stored ?? '', 'local_engage');
            $task->execute();
            $this->assertSame($stored ?? connect_wizard::STATE_READY, (new connect_wizard())->get_state());
        }
    }

    /**
     * A refused push puts the wizard in the error state with the Engage error code.
     */
    public function test_error_state(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([self::response('error')]);

        $result = $wizard->finish_setup();

        $this->assertFalse($result->is_success());
        $this->assertSame(connect_wizard::STATE_ERROR, $wizard->get_state());
        $this->assertSame(['code' => 'bad_signature', 'detail' => 'nope'], $wizard->get_last_error());
    }

    /**
     * Finish setup without a registered tool reports "not ready" and sends nothing.
     */
    public function test_finish_setup_without_tool(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        [$wizard, $transport] = $this->wizard([self::response('connected')]);

        $result = $wizard->finish_setup();

        $this->assertSame(push_result::NOT_READY, $result->code);
        $this->assertSame([], $transport->requests);
    }

    /**
     * Rotation replaces the token and pushes the new one.
     */
    public function test_rotate(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard, $transport] = $this->wizard([self::response('connected')]);
        $wizard->finish_setup();
        $old = provisioner::get_token();

        $result = $wizard->rotate();

        $this->assertTrue($result->is_success());
        $new = provisioner::get_token();
        $this->assertNotSame($old, $new);
        $this->assertSame($new, json_decode($transport->requests[1]['body'], true)['ws_token']);
    }

    /**
     * Disconnect revokes the token and drops back to the ready state.
     */
    public function test_disconnect(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([self::response('connected')]);
        $wizard->finish_setup();
        $token = provisioner::get_token();

        $this->assertSame(1, $wizard->disconnect());

        $this->assertNull(provisioner::get_token());
        $this->assertFalse($DB->record_exists('external_tokens', ['token' => $token]));
        $this->assertSame(connect_wizard::STATE_READY, $wizard->get_state());
    }

    /**
     * A reported login provider id is remembered.
     */
    public function test_login_provider_id_is_saved(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([[
            'status' => 200,
            'body' => json_encode([
                'status' => 'connected', 'connector_id' => '3',
                'login_provider_id' => '123e4567-e89b-12d3-a456-426614174000',
            ]),
        ]]);
        $wizard->finish_setup();
        $this->assertSame('123e4567-e89b-12d3-a456-426614174000', get_config('local_engage', 'loginproviderid'));
        if (provisioner::oauth_available()) {
            global $DB;
            $this->assertSame(
                self::ORIGIN . '/auth/callback/123e4567-e89b-12d3-a456-426614174000/',
                $DB->get_field('local_oauth2_client', 'redirect_uri', ['client_id' => provisioner::OAUTH_CLIENT_ID])
            );
        }
    }

    /**
     * Actions need the site configuration capability.
     */
    public function test_actions_require_capability(): void {
        $this->resetAfterTest();
        $this->setUser($this->getDataGenerator()->create_user());
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard, $transport] = $this->wizard([self::response('connected')]);

        foreach (['finish_setup', 'rotate', 'disconnect'] as $method) {
            try {
                $wizard->$method();
                $this->fail($method . ' ran without the capability');
            } catch (\required_capability_exception $exception) {
                $this->assertSame('nopermissions', $exception->errorcode);
            }
        }
        try {
            $wizard->start_registration(self::INVITE);
            $this->fail('start_registration ran without the capability');
        } catch (\required_capability_exception $exception) {
            $this->assertSame('nopermissions', $exception->errorcode);
        }
        $this->assertSame([], $transport->requests);
    }

    /**
     * A malformed IP restriction is refused before anything is created.
     */
    public function test_invalid_ip_restriction(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([self::response('connected')]);
        $this->expectException(\invalid_parameter_exception::class);
        $wizard->finish_setup('not an address');
    }

    /**
     * The registration start URL points at Moodle's own flow and carries a sesskey.
     */
    public function test_registration_start_url(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        $url = connect_wizard::registration_start_url(' ' . self::INVITE . ' ');
        $this->assertStringEndsWith('/mod/lti/startltiadvregistration.php', $url->get_path());
        $this->assertSame(self::INVITE, $url->get_param('url'));
        $this->assertSame(sesskey(), $url->get_param('sesskey'));
    }
}
