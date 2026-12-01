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
 * Event observers registered by local_engage.
 *
 * Observers run after the change is committed (internal set to false), so a rolled-back change never
 * nudges Engage.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

defined('MOODLE_INTERNAL') || die();

$observers = [
    [
        'eventname' => '\core\event\user_enrolment_created',
        'callback' => '\local_engage\observer::enrolment_changed',
        'internal' => false,
    ],
    [
        'eventname' => '\core\event\user_enrolment_deleted',
        'callback' => '\local_engage\observer::enrolment_changed',
        'internal' => false,
    ],
    [
        'eventname' => '\core\event\group_member_added',
        'callback' => '\local_engage\observer::group_changed',
        'internal' => false,
    ],
    [
        'eventname' => '\core\event\group_member_removed',
        'callback' => '\local_engage\observer::group_changed',
        'internal' => false,
    ],
    [
        'eventname' => '\core\event\cohort_member_added',
        'callback' => '\local_engage\observer::cohort_changed',
        'internal' => false,
    ],
    [
        'eventname' => '\core\event\cohort_member_removed',
        'callback' => '\local_engage\observer::cohort_changed',
        'internal' => false,
    ],
];
