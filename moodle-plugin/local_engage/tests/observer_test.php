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
 * Tests that membership changes queue one nudge per course and reason, and only when connected.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
#[\PHPUnit\Framework\Attributes\CoversClass(observer::class)]
final class observer_test extends \advanced_testcase {
    /**
     * Mark the site as connected to Engage.
     */
    private function connect(): void {
        set_config('wizardstate', connect_wizard::STATE_CONNECTED, 'local_engage');
    }

    /**
     * The nudge tasks waiting to run.
     *
     * @return \core\task\adhoc_task[]
     */
    private function queued(): array {
        return \core\task\manager::get_adhoc_tasks('local_engage\task\send_nudge');
    }

    /**
     * Enrolment, group and cohort changes queue nothing while the site is not connected.
     */
    public function test_nothing_is_queued_until_connected(): void {
        $this->resetAfterTest();
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
        $group = $this->getDataGenerator()->create_group(['courseid' => $course->id]);
        $this->getDataGenerator()->create_group_member(['groupid' => $group->id, 'userid' => $student->id]);
        $this->assertCount(0, $this->queued());
    }

    /**
     * Two enrolments in one course collapse into one queued nudge that carries no user id.
     */
    public function test_enrolments_in_a_course_collapse_into_one_nudge(): void {
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $this->getDataGenerator()->enrol_user($this->getDataGenerator()->create_user()->id, $course->id, 'student');
        $this->getDataGenerator()->enrol_user($this->getDataGenerator()->create_user()->id, $course->id, 'student');

        $tasks = $this->queued();
        $this->assertCount(1, $tasks);
        $this->assertSame(
            ['reason' => 'enrolment', 'courseid' => (int) $course->id],
            (array) reset($tasks)->get_custom_data()
        );
    }

    /**
     * Removing an enrolment is a change too, and it nudges the course it was in.
     */
    public function test_removing_an_enrolment_nudges_the_course(): void {
        global $DB;
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
        $DB->delete_records('task_adhoc');
        $instance = $DB->get_record('enrol', ['courseid' => $course->id, 'enrol' => 'manual'], '*', MUST_EXIST);
        enrol_get_plugin('manual')->unenrol_user($instance, $student->id);

        $tasks = $this->queued();
        $this->assertCount(1, $tasks);
        $this->assertSame(
            ['reason' => 'enrolment', 'courseid' => (int) $course->id],
            (array) reset($tasks)->get_custom_data()
        );
    }

    /**
     * Group membership changes nudge the course that owns the group.
     */
    public function test_group_changes_nudge_the_course(): void {
        global $DB;
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $group = $this->getDataGenerator()->create_group(['courseid' => $course->id]);
        $DB->delete_records('task_adhoc');
        groups_add_member($group->id, $student->id);

        $tasks = $this->queued();
        $this->assertCount(1, $tasks);
        $this->assertSame(
            ['reason' => 'group', 'courseid' => (int) $course->id],
            (array) reset($tasks)->get_custom_data()
        );
    }

    /**
     * Cohort changes belong to no course, so they carry course id 0.
     */
    public function test_cohort_changes_queue_a_cohort_nudge(): void {
        $this->resetAfterTest();
        $this->connect();
        $student = $this->getDataGenerator()->create_user();
        $cohort = $this->getDataGenerator()->create_cohort();
        cohort_add_member($cohort->id, $student->id);

        $tasks = $this->queued();
        $this->assertCount(1, $tasks);
        $this->assertSame(['reason' => 'cohort', 'courseid' => 0], (array) reset($tasks)->get_custom_data());
    }

    /**
     * A change that is rolled back is never announced, because the observers run after commit.
     */
    public function test_a_rolled_back_change_queues_no_nudge(): void {
        global $DB;
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $transaction = $DB->start_delegated_transaction();
        $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
        try {
            $transaction->rollback(new \moodle_exception('forcedrollback', 'local_engage'));
        } catch (\moodle_exception $exception) {
            // The rollback rethrows the exception it was given, so the change is undone.
            $this->assertSame('forcedrollback', $exception->errorcode);
        }
        $this->assertCount(0, $this->queued());
    }

    /**
     * A site whose setup is still waiting for approval is not connected, so it queues nothing.
     */
    public function test_a_pending_setup_queues_nothing(): void {
        $this->resetAfterTest();
        set_config('wizardstate', connect_wizard::STATE_WAITING_APPROVAL, 'local_engage');
        $course = $this->getDataGenerator()->create_course();
        $this->getDataGenerator()->enrol_user($this->getDataGenerator()->create_user()->id, $course->id, 'student');
        $this->assertCount(0, $this->queued());
    }
}
