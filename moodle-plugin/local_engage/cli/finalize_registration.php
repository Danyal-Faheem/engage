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
 * Finish the dynamically registered Engage LTI tool after Engage staff approved it.
 *
 * Moodle's Dynamic Registration always creates the tool with an embedded launch container and
 * without activity chooser visibility. This sets the container to "New window" and makes the
 * tool available in the activity chooser. With --activate it also activates a pending tool.
 * Idempotent.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

define('CLI_SCRIPT', true);

require(__DIR__ . '/../../../config.php');
require_once($CFG->libdir . '/clilib.php');

[$options, $unrecognised] = cli_get_params([
    'help' => false,
    'engage-url' => '',
    'activate' => false,
], ['h' => 'help']);

if ($unrecognised) {
    cli_error('Unknown option: ' . implode(' ', $unrecognised));
}

if ($options['help']) {
    echo "Set the Engage LTI tool to launch in a new window and show it in the activity chooser.

Options:
--engage-url=URL  Engage origin the tool was registered from (default: the configured Engage base URL)
--activate        Also activate the tool if Moodle left it pending
-h, --help        Print this help
";
    exit(0);
}

$origin = $options['engage-url'] !== ''
    ? \local_engage\engage_config::normalise_origin($options['engage-url'])
    : \local_engage\engage_config::get_base_url();
if ($origin === null) {
    cli_error('Give --engage-url (an http(s) origin) or set the Engage base URL in the plugin settings.');
}

\core\session\manager::set_user(get_admin());
$ids = $options['activate']
    ? \local_engage\lti_tool_manager::activate_and_configure_types($origin)
    : \local_engage\lti_tool_manager::configure_types($origin);
if (!$ids) {
    cli_error("No LTI 1.3 tool registered from {$origin} was found. Register Moodle with Engage first.");
}
echo 'Updated LTI tool type(s): ' . implode(', ', $ids) . "\n";
exit(0);
