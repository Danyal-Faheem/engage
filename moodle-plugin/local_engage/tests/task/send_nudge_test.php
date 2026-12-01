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

namespace local_engage\task;

use local_engage\connect_wizard;
use local_engage\pusher;
use local_engage\tests\fixtures\fake_http_transport;

#[\PHPUnit\Framework\Attributes\CoversClass(send_nudge::class)]
/**
 * Tests for the adhoc task that sends a membership-change nudge.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\task\send_nudge
 */
final class send_nudge_test extends \advanced_testcase {
    /** @var string The Engage origin the test site is connected to. */
    private const ORIGIN = 'https://engage.example.edu';

    /**
     * Load the fake HTTP transport.
     */
    public static function setUpBeforeClass(): void {
        parent::setUpBeforeClass();
        require_once(__DIR__ . '/../fixtures/fake_http_transport.php');
    }

    /**
     * Connect the test site: a tool registration for the origin and the connected state.
     */
    private function connect(): void {
        global $CFG, $DB;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $DB->insert_record('lti_types', (object) [
            'name' => 'Engage', 'baseurl' => self::ORIGIN . '/lti/launch/', 'tooldomain' => 'engage.example.edu',
            'state' => LTI_TOOL_STATE_CONFIGURED, 'course' => get_site()->id,
            'coursevisible' => LTI_COURSEVISIBLE_PRECONFIGURED, 'ltiversion' => LTI_VERSION_1P3,
            'clientid' => 'client-xyz', 'createdby' => 2, 'timecreated' => time(), 'timemodified' => time(),
        ]);
        set_config('baseurl', self::ORIGIN, 'local_engage');
        set_config('wizardstate', connect_wizard::STATE_CONNECTED, 'local_engage');
    }

    /**
     * Build a nudge task with its custom data.
     *
     * @param array $data The reason and course id.
     * @param fake_http_transport $transport The transport the task will use.
     * @return send_nudge
     */
    private function task(array $data, fake_http_transport $transport): send_nudge {
        $task = new send_nudge();
        $task->set_custom_data($data);
        $task->set_pusher(new pusher($transport));
        return $task;
    }

    /**
     * A course nudge is signed for the connected Engage and names the reason and course only.
     */
    public function test_sends_a_signed_nudge_for_the_course(): void {
        global $CFG;
        $this->resetAfterTest();
        $this->connect();
        $transport = new fake_http_transport([['status' => 200, 'body' => json_encode(['status' => 'nudged'])]]);

        $this->task(['reason' => 'enrolment', 'courseid' => 42], $transport)->execute();

        $this->assertCount(1, $transport->requests);
        $request = $transport->requests[0];
        $this->assertSame(self::ORIGIN . '/lti/platform/nudge/', $request['url']);
        $this->assertSame(
            ['base_url' => $CFG->wwwroot, 'action' => 'nudge', 'reason' => 'enrolment', 'course_id' => '42'],
            json_decode($request['body'], true)
        );
        [, $claims] = fake_http_transport::decode_assertion($request['headers']);
        $this->assertSame('client-xyz', $claims['aud']);
    }

    /**
     * A cohort nudge carries no course id.
     */
    public function test_a_cohort_nudge_has_no_course(): void {
        $this->resetAfterTest();
        $this->connect();
        $transport = new fake_http_transport([['status' => 200, 'body' => json_encode(['status' => 'nudged'])]]);

        $this->task(['reason' => 'cohort', 'courseid' => 0], $transport)->execute();

        $this->assertCount(1, $transport->requests);
        $this->assertArrayNotHasKey('course_id', json_decode($transport->requests[0]['body'], true));
    }

    /**
     * Nothing is sent once the site has disconnected, so a stale task cannot re-announce it.
     */
    public function test_nothing_is_sent_after_a_disconnect(): void {
        $this->resetAfterTest();
        $this->connect();
        set_config('wizardstate', '', 'local_engage');
        $transport = new fake_http_transport([['status' => 200, 'body' => json_encode(['status' => 'nudged'])]]);

        $this->task(['reason' => 'group', 'courseid' => 42], $transport)->execute();

        $this->assertCount(0, $transport->requests);
    }

    /**
     * Nothing is sent without a tool registration for the Engage origin.
     */
    public function test_nothing_is_sent_without_a_tool_registration(): void {
        global $DB;
        $this->resetAfterTest();
        $this->connect();
        $DB->delete_records('lti_types');
        $transport = new fake_http_transport([['status' => 200, 'body' => json_encode(['status' => 'nudged'])]]);

        $this->task(['reason' => 'group', 'courseid' => 42], $transport)->execute();

        $this->assertCount(0, $transport->requests);
    }

    /**
     * A reason the task does not know is dropped without a request.
     */
    public function test_an_unknown_reason_is_dropped(): void {
        $this->resetAfterTest();
        $this->connect();
        $transport = new fake_http_transport([['status' => 200, 'body' => json_encode(['status' => 'nudged'])]]);

        $this->task(['reason' => 'roles', 'courseid' => 42], $transport)->execute();

        $this->assertCount(0, $transport->requests);
    }

    /**
     * A refusal or an unreachable Engage is printed for the cron log, and does not throw or retry.
     */
    public function test_a_refused_nudge_is_logged_not_thrown(): void {
        $this->resetAfterTest();
        $this->connect();
        $transport = new fake_http_transport([['status' => 0, 'body' => '', 'error' => 'timeout']]);
        $this->expectOutputRegex('/did not accept a enrolment nudge/');

        $this->task(['reason' => 'enrolment', 'courseid' => 42], $transport)->execute();

        $this->assertCount(1, $transport->requests);
    }
}
