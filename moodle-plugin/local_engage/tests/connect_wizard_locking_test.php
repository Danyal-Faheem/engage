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
 * Tests for connect wizard locking, timeout preservation, and disconnect cleanup.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\connect_wizard
 */
final class connect_wizard_locking_test extends \advanced_testcase {
    /**
     * Load the fake HTTP transport.
     */
    public static function setUpBeforeClass(): void {
        parent::setUpBeforeClass();
        require_once(__DIR__ . '/fixtures/fake_http_transport.php');
    }

    /** @var string The Engage origin used by the tests. */
    private const ORIGIN = 'https://engage.example.edu';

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
     * Build a lock factory that refuses every lock acquisition.
     *
     * @return \core\lock\lock_factory
     */
    private function busy_lock_factory(): \core\lock\lock_factory {
        return new class ('connect_wizard_test') implements \core\lock\lock_factory {
            /**
             * Constructor required by the lock_factory interface.
             *
             * @param string $type The lock type this factory serves.
             */
            public function __construct($type) {
            }

            /**
             * Whether the lock factory is available.
             *
             * @return bool
             */
            public function is_available(): bool {
                return true;
            }

            /**
             * Simulate lock contention by returning false.
             *
             * @param string $resource Resource key.
             * @param int $timeout Timeout seconds.
             * @param int $maxlifetime Max lifetime seconds.
             * @return \core\lock\lock|bool
             */
            public function get_lock($resource, $timeout, $maxlifetime = 86400) {
                return false;
            }

            /**
             * Release a lock.
             *
             * @param \core\lock\lock $lock The lock.
             * @return bool
             */
            public function release_lock(\core\lock\lock $lock): bool {
                return true;
            }

            /**
             * Report auto-release support.
             *
             * @return bool
             */
            public function supports_auto_release(): bool {
                return true;
            }

            /**
             * Report recursion support.
             *
             * @return bool
             */
            public function supports_recursion(): bool {
                return false;
            }

            /**
             * Report timeout support.
             *
             * @return bool
             */
            public function supports_timeout(): bool {
                return true;
            }
        };
    }

    /**
     * Build a fake connected HTTP response.
     *
     * @param string|null $providerid Optional login provider UUID.
     * @return array
     */
    private static function connected_response(?string $providerid = null): array {
        return ['status' => 200, 'body' => json_encode([
            'status' => 'connected', 'connector_id' => '3', 'login_provider_id' => $providerid,
        ])];
    }

    /**
     * Lock contention returns BUSY without minting, revoking, or clobbering STATE_CONNECTED.
     */
    public function test_lock_contention_returns_busy_without_side_effects(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();

        $transport = new tests\fixtures\fake_http_transport([self::connected_response()]);
        $wizard = new connect_wizard(new pusher($transport));
        $this->assertTrue($wizard->finish_setup()->is_success());
        $token = provisioner::get_token();
        $this->assertNotEmpty($token);

        $contended = new connect_wizard(new pusher($transport), $this->busy_lock_factory());

        foreach (['finish_setup', 'rotate', 'retry_push'] as $method) {
            $result = $contended->$method();
            $this->assertSame(push_result::BUSY, $result->code);
            $this->assertSame('result_busy', $result->get_string_identifier());
            $this->assertSame(connect_wizard::STATE_CONNECTED, $wizard->get_state());
            $this->assertNull($wizard->get_last_error());
        }
        try {
            $contended->disconnect();
            $this->fail('Expected disconnect to throw result_busy when contended.');
        } catch (\moodle_exception $exception) {
            $this->assertSame('result_busy', $exception->errorcode);
        }
        $this->assertSame(connect_wizard::STATE_CONNECTED, $wizard->get_state());
        $this->assertSame($token, provisioner::get_token());
        $this->assertSame(1, $DB->count_records('external_tokens'));
        $this->assertCount(1, $transport->requests);
    }

    /**
     * An UNREACHABLE timeout on rotate preserves the new token and old OAuth secret until retry succeeds.
     */
    public function test_unreachable_timeout_preserves_token_and_retry_converges(): void {
        global $DB;
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();

        $transport = new tests\fixtures\fake_http_transport([
            self::connected_response(),
            ['status' => 0, 'body' => '', 'error' => 'timed out'],
            self::connected_response('123e4567-e89b-12d3-a456-426614174000'),
        ]);
        $wizard = new connect_wizard(new pusher($transport));
        $this->assertTrue($wizard->finish_setup()->is_success());
        $oldtoken = provisioner::get_token();
        $oldoauth = oauth_client_manager::read_client();

        $timeout = $wizard->rotate();
        $this->assertSame(push_result::UNREACHABLE, $timeout->code);
        $this->assertSame(connect_wizard::STATE_ERROR, $wizard->get_state());
        $newtoken = provisioner::get_token();
        $this->assertNotSame($oldtoken, $newtoken);
        $this->assertSame(2, $DB->count_records('external_tokens'));
        if (oauth_client_manager::is_available()) {
            $this->assertSame($oldoauth['client_secret'], oauth_client_manager::read_client()['client_secret']);
        }

        $retry = $wizard->retry_push();
        $this->assertTrue($retry->is_success());
        $this->assertSame(connect_wizard::STATE_CONNECTED, $wizard->get_state());
        $this->assertSame($newtoken, provisioner::get_token());
        $this->assertSame(1, $DB->count_records('external_tokens'));
        $this->assertFalse($DB->record_exists('external_tokens', ['token' => $oldtoken]));
    }

    /**
     * Disconnect revokes tokens, clears loginproviderid, and deletes the OAuth client when present.
     */
    public function test_disconnect_clears_loginproviderid_and_deletes_oauth_client(): void {
        $this->resetAfterTest();
        $this->setAdminUser();
        set_config('baseurl', self::ORIGIN, 'local_engage');
        $this->register_tool();

        $transport = new tests\fixtures\fake_http_transport([
            self::connected_response('123e4567-e89b-12d3-a456-426614174000'),
        ]);
        $wizard = new connect_wizard(new pusher($transport));
        $this->assertTrue($wizard->finish_setup()->is_success());
        $this->assertSame('123e4567-e89b-12d3-a456-426614174000', get_config('local_engage', 'loginproviderid'));

        $this->assertSame(1, $wizard->disconnect());
        $this->assertSame('', (string) get_config('local_engage', 'loginproviderid'));
        $this->assertNull(oauth_client_manager::read_client());
        $this->assertNull(provisioner::get_token());
    }
}
