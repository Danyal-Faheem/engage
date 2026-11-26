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
use local_engage\push_result;

/**
 * Retries the credential push while Engage has not approved the registration yet.
 *
 * Disabled by default (see db/tasks.php). It never rotates credentials.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class retry_push extends \core\task\scheduled_task {
    /**
     * The task name shown in the scheduled tasks list.
     *
     * @return string
     */
    public function get_name(): string {
        return get_string('task_retrypush', 'local_engage');
    }

    /**
     * Push again when the wizard is waiting for approval or hit a transient unreachable error.
     */
    public function execute(): void {
        $wizard = new connect_wizard();
        $state = $wizard->get_state();
        $lasterror = $wizard->get_last_error();
        $isunreachable = $state === connect_wizard::STATE_ERROR
            && ($lasterror['code'] ?? '') === push_result::UNREACHABLE;
        if ($state === connect_wizard::STATE_WAITING_APPROVAL || $isunreachable) {
            $wizard->retry_push();
        }
    }
}
