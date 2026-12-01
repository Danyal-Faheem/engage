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
 * Event observers that queue a nudge, so Engage syncs a membership change soon.
 *
 * Observers only queue an adhoc task. The HTTP call happens in the task, during cron, so a slow or
 * unreachable Engage never delays the user action that caused the change. A queued task is coalesced
 * with an identical one that has not run yet. Its data holds the course id and the reason, never a
 * user id, so the task table stores no personal data.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class observer {
    /** @var array<string, bool> Nudges this process queued since one last ran, keyed by reason and course. */
    private static array $queuedkeys = [];

    /**
     * Forget the nudges this process has queued, because one of them has run.
     *
     * Only a nudge that is still waiting in the queue may stand in for a repeat, so the task calls
     * this as it starts.
     */
    public static function forget_queued(): void {
        self::$queuedkeys = [];
    }

    /**
     * A user was enrolled in, or removed from, a course.
     *
     * @param \core\event\base $event The enrolment event.
     */
    public static function enrolment_changed(\core\event\base $event): void {
        self::queue('enrolment', (int) $event->courseid);
    }

    /**
     * A user was added to, or removed from, a course group.
     *
     * @param \core\event\base $event The group membership event.
     */
    public static function group_changed(\core\event\base $event): void {
        self::queue('group', (int) $event->courseid);
    }

    /**
     * A user was added to, or removed from, a cohort. A cohort belongs to no course, so the event's
     * course id is 0.
     *
     * @param \core\event\base $event The cohort membership event.
     */
    public static function cohort_changed(\core\event\base $event): void {
        self::queue('cohort', (int) $event->courseid);
    }

    /**
     * Queue one nudge for a reason and course, when the site is connected to Engage.
     *
     * A failure here is logged for developers and never reaches the user action that fired the event.
     *
     * @param string $reason One of pusher::NUDGE_REASONS.
     * @param int $courseid The Moodle course id, or 0 for a change that belongs to no course.
     */
    private static function queue(string $reason, int $courseid): void {
        try {
            if (!connect_wizard::is_connected()) {
                return;
            }
            // A bulk change queues one nudge per course and reason, not one per user. The key skips
            // the queue lookup for the repeats.
            $key = $reason . ':' . $courseid;
            if (isset(self::$queuedkeys[$key])) {
                return;
            }
            $task = new \local_engage\task\send_nudge();
            $task->set_custom_data(['reason' => $reason, 'courseid' => $courseid]);
            \core\task\manager::queue_adhoc_task($task, true);
            self::$queuedkeys[$key] = true;
        } catch (\Throwable $exception) {
            debugging('Could not queue an Engage nudge: ' . $exception->getMessage(), DEBUG_DEVELOPER);
        }
    }
}
