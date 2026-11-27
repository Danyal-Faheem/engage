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

namespace local_engage\privacy;

use core_privacy\local\metadata\collection;

/**
 * Privacy provider for local_engage.
 *
 * The plugin stores no personal data itself: the connector account, role, web service token and
 * OAuth client rows belong to Moodle core and local_oauth2. It does enable an external system
 * (Engage) to read personal data from this site through web services, and that is declared here.
 * Self-service export and tombstone erasure of data held by Engage are handled in Engage under
 * /me/settings (or via Engage's `engage_erase_user` and `engage_forget_lms_user` commands), not
 * in Moodle.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class provider implements
    \core_privacy\local\metadata\null_provider,
    \core_privacy\local\metadata\provider {
    /**
     * Explain why this plugin stores no personal data of its own.
     *
     * @return string The language string identifier.
     */
    public static function get_reason(): string {
        return 'privacy:metadata';
    }

    /**
     * Describe the data sent to the external Engage system.
     *
     * @param collection $collection The metadata collection to add to.
     * @return collection The collection with the external location added.
     */
    public static function get_metadata(collection $collection): collection {
        $collection->add_external_location_link('engage', [
            'userid' => 'privacy:metadata:engage:userid',
            'username' => 'privacy:metadata:engage:username',
            'fullname' => 'privacy:metadata:engage:fullname',
            'roles' => 'privacy:metadata:engage:roles',
            'groups' => 'privacy:metadata:engage:groups',
            'cohorts' => 'privacy:metadata:engage:cohorts',
        ], 'privacy:metadata:engage');
        return $collection;
    }
}
