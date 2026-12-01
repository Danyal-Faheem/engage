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

#[\PHPUnit\Framework\Attributes\CoversClass(observer::class)]
/**
 * Tests that membership changes queue one nudge per course and reason, and only when connected.
 *
 * Moodle notifies external observers only after a database commit, and a PHPUnit test runs inside
 * a transaction that is never committed. The helper below therefore captures the events an action
 * triggers and hands them to the callables that db/events.php registered, which is what Moodle does
 * after commit. The wiring test checks that registration itself.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\observer
 */
final class observer_test extends \advanced_testcase {
    /** @var string[] The membership events the plugin observes, each with its reason. */
    private const OBSERVED = [
        'core\event\user_enrolment_created' => 'enrolment',
        'core\event\user_enrolment_deleted' => 'enrolment',
        'core\event\group_member_added' => 'group',
        'core\event\group_member_removed' => 'group',
        'core\event\cohort_member_added' => 'cohort',
        'core\event\cohort_member_removed' => 'cohort',
    ];

    /**
     * Start each test with no nudge remembered from an earlier test in this process.
     */
    protected function setUp(): void {
        parent::setUp();
        observer::forget_queued();
    }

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
     * Run an action, then give the events it triggered to the plugin's registered observers.
     *
     * @param \Closure $action The change to make, such as an enrolment.
     */
    private function act(\Closure $action): void {
        $sink = $this->redirectEvents();
        $action();
        $events = $sink->get_events();
        $sink->close();
        $registered = \core\event\manager::get_all_observers();
        foreach ($events as $event) {
            $name = ltrim($event->eventname, '\\');
            foreach ($registered as $eventname => $observers) {
                if (ltrim($eventname, '\\') !== $name) {
                    continue;
                }
                foreach ($observers as $observer) {
                    if (str_contains((string) $observer->callable, 'local_engage\\observer::')) {
                        call_user_func($observer->callable, $event);
                    }
                }
            }
        }
    }

    /**
     * Every membership event is registered for the observer, after commit, with the right reason.
     */
    public function test_membership_events_are_registered_after_commit(): void {
        $this->resetAfterTest();
        $registered = \core\event\manager::get_all_observers();
        foreach (self::OBSERVED as $eventname => $reason) {
            $found = false;
            foreach ($registered as $name => $observers) {
                if (ltrim($name, '\\') !== $eventname) {
                    continue;
                }
                foreach ($observers as $observer) {
                    if (str_contains((string) $observer->callable, 'local_engage\\observer::')) {
                        $this->assertFalse($observer->internal, $eventname);
                        $found = true;
                    }
                }
            }
            $this->assertTrue($found, "No local_engage observer for $eventname ($reason)");
        }
    }

    /**
     * Enrolment, group and cohort changes queue nothing while the site is not connected.
     */
    public function test_nothing_is_queued_until_connected(): void {
        $this->resetAfterTest();
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $group = $this->getDataGenerator()->create_group(['courseid' => $course->id]);
        $cohort = $this->getDataGenerator()->create_cohort();
        $this->act(function () use ($course, $student, $group, $cohort): void {
            $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
            groups_add_member($group->id, $student->id);
            cohort_add_member($cohort->id, $student->id);
        });
        $this->assertCount(0, $this->queued());
    }

    /**
     * A site whose setup is still waiting for approval is not connected, so it queues nothing.
     */
    public function test_a_pending_setup_queues_nothing(): void {
        $this->resetAfterTest();
        set_config('wizardstate', connect_wizard::STATE_WAITING_APPROVAL, 'local_engage');
        $course = $this->getDataGenerator()->create_course();
        $student = $this->getDataGenerator()->create_user();
        $this->act(function () use ($course, $student): void {
            $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
        });
        $this->assertCount(0, $this->queued());
    }

    /**
     * Two enrolments in one course collapse into one queued nudge that carries no user id.
     */
    public function test_enrolments_in_a_course_collapse_into_one_nudge(): void {
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $first = $this->getDataGenerator()->create_user();
        $second = $this->getDataGenerator()->create_user();
        $this->act(function () use ($course, $first, $second): void {
            $this->getDataGenerator()->enrol_user($first->id, $course->id, 'student');
            $this->getDataGenerator()->enrol_user($second->id, $course->id, 'student');
        });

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
        $this->act(function () use ($instance, $student): void {
            enrol_get_plugin('manual')->unenrol_user($instance, $student->id);
        });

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
        // Enrol first: groups_add_member() refuses a user who is not enrolled. Then start clean.
        $this->getDataGenerator()->enrol_user($student->id, $course->id, 'student');
        $DB->delete_records('task_adhoc');
        $this->act(function () use ($group, $student): void {
            groups_add_member($group->id, $student->id);
        });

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
        $this->act(function () use ($cohort, $student): void {
            cohort_add_member($cohort->id, $student->id);
        });

        $tasks = $this->queued();
        $this->assertCount(1, $tasks);
        $this->assertSame(['reason' => 'cohort', 'courseid' => 0], (array) reset($tasks)->get_custom_data());
    }

    /**
     * A nudge that has run no longer stands in for a later change, even in the same cron process.
     */
    public function test_a_later_change_queues_again_once_the_nudge_has_run(): void {
        global $DB;
        $this->resetAfterTest();
        $this->connect();
        $course = $this->getDataGenerator()->create_course();
        $first = $this->getDataGenerator()->create_user();
        $second = $this->getDataGenerator()->create_user();
        $this->act(function () use ($course, $first): void {
            $this->getDataGenerator()->enrol_user($first->id, $course->id, 'student');
        });
        $tasks = $this->queued();
        $this->assertCount(1, $tasks);

        // Cron runs the nudge in this process, then removes it from the queue.
        reset($tasks)->execute();
        $DB->delete_records('task_adhoc');
        $this->act(function () use ($course, $second): void {
            $this->getDataGenerator()->enrol_user($second->id, $course->id, 'student');
        });

        $this->assertCount(1, $this->queued());
    }
}
