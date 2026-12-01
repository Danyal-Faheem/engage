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
use local_engage\engage_config;
use local_engage\lti_tool_manager;
use local_engage\observer;
use local_engage\pusher;

/**
 * Sends one membership-change nudge to Engage.
 *
 * Adhoc, so it runs during cron and an HTTP call never sits inside a user request. A refusal or an
 * unreachable Engage is printed to the cron output and not retried: Engage's scheduled sync picks
 * up any change a nudge missed.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class send_nudge extends \core\task\adhoc_task {
    /** @var pusher|null The HTTP layer; null builds the default when the task runs. */
    private ?pusher $pusher = null;

    /**
     * Replace the HTTP layer, for tests.
     *
     * @param pusher|null $pusher The pusher to use, or null for the default.
     */
    public function set_pusher(?pusher $pusher): void {
        $this->pusher = $pusher;
    }

    /**
     * Send the nudge, unless the site has since disconnected or has no tool registration.
     */
    public function execute(): void {
        // Cron runs adhoc tasks in one process, so a change made after this nudge has run must
        // queue another one. The observer must not treat it as already queued.
        observer::forget_queued();
        $data = (array) $this->get_custom_data();
        $reason = (string) ($data['reason'] ?? '');
        $courseid = (int) ($data['courseid'] ?? 0);
        if (!in_array($reason, pusher::NUDGE_REASONS, true) || !connect_wizard::is_connected()) {
            return;
        }
        $origin = engage_config::get_base_url();
        $type = $origin !== null ? lti_tool_manager::find_type($origin) : null;
        if ($origin === null || $type === null) {
            return;
        }
        $pusher = $this->pusher ?? new pusher();
        $accepted = $pusher->nudge(
            $origin,
            (string) $type->clientid,
            $reason,
            $courseid > 0 ? (string) $courseid : null
        );
        if (!$accepted) {
            mtrace('local_engage: Engage did not accept a ' . $reason . ' nudge; its scheduled sync will catch up.');
        }
    }
}
