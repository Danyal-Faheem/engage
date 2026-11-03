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

/**
 * External service used by the Engage connector.
 *
 * Only these read functions are exposed. The service is restricted to authorised users, so it
 * is unusable until the provisioning command authorises the connector account.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

defined('MOODLE_INTERNAL') || die();

$services = [
    // The name must be unique among external services; it is not the shortname used by the plugin.
    'Engage connector (local_engage)' => [
        'functions' => [
            'core_course_get_courses_by_field',
            'core_enrol_get_enrolled_users',
            'core_cohort_search_cohorts',
            'core_cohort_get_cohorts',
            'core_cohort_get_cohort_members',
        ],
        'restrictedusers' => 1,
        'enabled' => 1,
        'shortname' => 'local_engage_connector',
        'downloadfiles' => 0,
        'uploadfiles' => 0,
    ],
];
