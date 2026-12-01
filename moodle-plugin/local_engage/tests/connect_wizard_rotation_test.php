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
/**
 * Tests for connect wizard credential rotation, disconnection, capability checks and input validation.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\connect_wizard
 */
final class connect_wizard_rotation_test extends \advanced_testcase {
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
     * A failed credential rotation preserves the existing token and OAuth client secret.
     */
    public function test_failed_rotate_keeps_old_token_and_oauth_secret(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([self::response('connected'), self::response('error')]);
        $wizard->finish_setup();
        $oldtoken = provisioner::get_token();
        $oldoauth = oauth_client_manager::read_client();
        $this->assertNotEmpty($oldtoken);

        $result = $wizard->rotate();

        $this->assertFalse($result->is_success());
        $this->assertSame($oldtoken, provisioner::get_token());
        $this->assertSame(1, $DB->count_records('external_tokens'));
        if (oauth_client_manager::is_available()) {
            $this->assertNotNull($oldoauth);
            $this->assertSame($oldoauth['client_secret'], oauth_client_manager::read_client()['client_secret']);
        }
    }

    /**
     * A failed repeated finish setup on a connected site preserves the existing token and OAuth secret.
     */
    public function test_failed_repeated_finish_keeps_old_token(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([self::response('connected'), self::response('error')]);
        $wizard->finish_setup();
        $oldtoken = provisioner::get_token();
        $oldoauth = oauth_client_manager::read_client();
        $this->assertNotEmpty($oldtoken);

        $result = $wizard->finish_setup();

        $this->assertFalse($result->is_success());
        $this->assertSame($oldtoken, provisioner::get_token());
        $this->assertSame(1, $DB->count_records('external_tokens'));
        if (oauth_client_manager::is_available()) {
            $this->assertNotNull($oldoauth);
            $this->assertSame($oldoauth['client_secret'], oauth_client_manager::read_client()['client_secret']);
        }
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
     * A disconnect tells Engage, and reports that Engage accepted the notice.
     */
    public function test_disconnect_notifies_engage(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard, $transport] = $this->wizard([
            self::response('connected'),
            ['status' => 200, 'body' => json_encode(['status' => 'disconnected'])],
        ]);
        $wizard->finish_setup();

        $wizard->disconnect();

        $this->assertTrue($wizard->disconnect_notified_engage());
        $this->assertStringEndsWith('/lti/platform/disconnect/', $transport->requests[1]['url']);
    }

    /**
     * An unreachable Engage does not stop the local disconnect, and is reported as not notified.
     */
    public function test_disconnect_still_clears_locally_when_engage_is_unreachable(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();
        [$wizard] = $this->wizard([
            self::response('connected'),
            ['status' => 0, 'body' => '', 'error' => 'timeout'],
        ]);
        $wizard->finish_setup();
        $token = provisioner::get_token();

        $wizard->disconnect();

        $this->assertFalse($wizard->disconnect_notified_engage());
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
        if (oauth_client_manager::is_available()) {
            global $DB;
            $this->assertSame(
                self::ORIGIN . '/auth/callback/123e4567-e89b-12d3-a456-426614174000/',
                $DB->get_field(
                    'local_oauth2_client',
                    'redirect_uri',
                    ['client_id' => oauth_client_manager::OAUTH_CLIENT_ID]
                )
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
