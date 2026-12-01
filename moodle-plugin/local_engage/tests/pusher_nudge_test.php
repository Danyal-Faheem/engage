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

use local_engage\tests\fixtures\fake_http_transport;

#[\PHPUnit\Framework\Attributes\CoversClass(pusher::class)]
/**
 * Tests for the membership-change nudge sent by the signed pusher.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\pusher
 */
final class pusher_nudge_test extends \advanced_testcase {
    /**
     * Load the fake HTTP transport.
     */
    public static function setUpBeforeClass(): void {
        parent::setUpBeforeClass();
        require_once(__DIR__ . '/fixtures/fake_http_transport.php');
    }

    /**
     * A nudge is signed for the base URL, the action, the reason and the course, and needs a "nudged"
     * answer.
     */
    public function test_nudge_sends_signed_reason_and_course_only(): void {
        global $CFG;
        $this->resetAfterTest();
        $transport = new fake_http_transport([[
            'status' => 200,
            'body' => json_encode(['status' => 'nudged']),
        ]]);

        $this->assertTrue((new pusher($transport))->nudge('https://engage.example.edu', 'cid', 'group', '42'));

        $request = $transport->requests[0];
        $this->assertSame('https://engage.example.edu/lti/platform/nudge/', $request['url']);
        $this->assertSame(
            ['base_url' => $CFG->wwwroot, 'action' => 'nudge', 'reason' => 'group', 'course_id' => '42'],
            json_decode($request['body'], true)
        );
        [, $claims] = fake_http_transport::decode_assertion($request['headers']);
        $this->assertSame('cid', $claims['aud']);
        $this->assertSame(hash('sha256', $request['body']), $claims['bsh']);
    }

    /**
     * A cohort change has no course, so the nudge carries none.
     */
    public function test_cohort_nudge_has_no_course_id(): void {
        $this->resetAfterTest();
        $transport = new fake_http_transport([[
            'status' => 200,
            'body' => json_encode(['status' => 'nudged']),
        ]]);

        $this->assertTrue((new pusher($transport))->nudge('https://engage.example.edu', 'cid', 'cohort'));

        $this->assertArrayNotHasKey('course_id', json_decode($transport->requests[0]['body'], true));
    }

    /**
     * Anything other than a 2xx "nudged" answer is reported as not accepted.
     */
    public function test_nudge_reports_only_an_accepted_notice(): void {
        $this->resetAfterTest();
        $answers = [
            ['status' => 200, 'body' => json_encode(['status' => 'connected'])],
            ['status' => 200, 'body' => json_encode(['status' => 'disconnected'])],
            ['status' => 429, 'body' => json_encode(['error' => 'rate_limited', 'detail' => 'slow'])],
            ['status' => 0, 'body' => '', 'error' => 'timeout'],
        ];
        foreach ($answers as $answer) {
            $pusher = new pusher(new fake_http_transport([$answer]));
            $this->assertFalse($pusher->nudge('https://engage.example.edu', 'cid', 'enrolment', '7'));
        }
    }
}
