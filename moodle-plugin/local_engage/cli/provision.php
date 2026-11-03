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
 * Provision the Engage connector: role, account, restricted service, token and optional OAuth client.
 *
 * Idempotent. Re-running rotates the web service token (and the OAuth client secret with
 * --oauth). The only stdout output is one JSON document for the Engage operator, which holds
 * secrets: redirect it to a protected place or copy it straight into the Engage environment.
 * Progress and notes go to stderr. Nothing secret is logged or stored by this plugin.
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
    'provider-id' => '',
    'oauth' => false,
    'ip-restriction' => '',
    'hidden-courses' => false,
    'adopt-existing' => false,
], ['h' => 'help']);

if ($unrecognised) {
    cli_error('Unknown option: ' . implode(' ', $unrecognised));
}

if ($options['help']) {
    echo "Provision the Engage connector (role, account, web service token, optional OAuth client).

Options:
--engage-url=URL        Engage origin, e.g. https://engage.example.edu (required with --oauth)
--provider-id=UUID      Engage login provider id (required with --oauth)
--oauth                 Also create the OAuth client in local_oauth2 (rotates its secret)
--ip-restriction=LIST   Restrict the token to these IPs/CIDRs (Engage's egress address), comma separated
--hidden-courses        Also let the connector see hidden courses
--adopt-existing        Take over an existing 'engage_connector' account this plugin did not create
                        (its password is replaced; it must hold no other role assignment)
-h, --help              Print this help

Prints one JSON document with the connector token (and OAuth client secret) to stdout. Re-running
rotates both and invalidates the previous ones until the Engage environment is updated. Keep the
output secret: run with umask 077 and redirect to a file that only you can read.
";
    exit(0);
}

$engageorigin = '';
if ($options['engage-url'] !== '') {
    $engageorigin = (string) \local_engage\engage_config::normalise_origin($options['engage-url']);
    if ($engageorigin === '') {
        cli_error('--engage-url must be an http(s) origin without a path.');
    }
}
if ($options['oauth']) {
    if ($engageorigin === '' || !\local_engage\engage_config::is_uuid((string) $options['provider-id'])) {
        cli_error('--oauth needs --engage-url and --provider-id (the UUID of the Moodle login provider in Engage).');
    }
}
if (!\local_engage\provisioner::is_valid_ip_restriction((string) $options['ip-restriction'])) {
    cli_error('--ip-restriction must be a comma separated list of IP addresses or CIDR ranges.');
}

\core\session\manager::set_user(get_admin());

try {
    $result = \local_engage\provisioner::provision([
        'ipRestriction' => $options['ip-restriction'],
        'hiddenCourses' => (bool) $options['hidden-courses'],
        'adoptExisting' => (bool) $options['adopt-existing'],
        'oauth' => (bool) $options['oauth'],
        'engageOrigin' => $engageorigin,
        'providerId' => (string) $options['provider-id'],
    ]);
} catch (\moodle_exception $exception) {
    // Nothing has been rotated or printed when the account check fails.
    cli_error($exception->getMessage());
}

foreach ($result['notes'] as $note) {
    fwrite(STDERR, $note . "\n");
}
fwrite(STDERR, "Provisioned. The JSON below contains secrets; they are shown only now.\n");
echo json_encode(
    ['connector' => $result['connector'], 'login_provider' => $result['login_provider']],
    JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES
) . "\n";
exit(0);
