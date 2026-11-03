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
 * Admin settings for local_engage.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

defined('MOODLE_INTERNAL') || die();

if ($hassiteconfig) {
    $settings = new admin_settingpage('local_engage', get_string('pluginname', 'local_engage'));
    $ADMIN->add('localplugins', $settings);

    $settings->add(new admin_setting_configtext(
        'local_engage/baseurl',
        get_string('baseurl', 'local_engage'),
        get_string('baseurl_desc', 'local_engage'),
        '',
        PARAM_URL
    ));
    $settings->add(new admin_setting_configtext(
        'local_engage/loginproviderid',
        get_string('loginproviderid', 'local_engage'),
        get_string('loginproviderid_desc', 'local_engage'),
        '',
        '/^([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})?$/'
    ));
    $settings->add(new admin_setting_configcheckbox(
        'local_engage/shownav',
        get_string('shownav', 'local_engage'),
        get_string('shownav_desc', 'local_engage'),
        0
    ));

    $ADMIN->add('server', new admin_externalpage(
        'local_engage_connect',
        get_string('connecttitle', 'local_engage'),
        new moodle_url('/local/engage/connect.php'),
        'moodle/site:config'
    ));
    $ADMIN->add('localplugins', new admin_externalpage(
        'local_engage_register',
        get_string('registerlink', 'local_engage'),
        new moodle_url('/local/engage/register.php'),
        'moodle/site:config'
    ));
}
