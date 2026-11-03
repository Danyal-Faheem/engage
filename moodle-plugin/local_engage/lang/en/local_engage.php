<?php
// SPDX-License-Identifier: GPL-3.0-or-later
// This file is part of Moodle - http://moodle.org/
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
// along with Moodle.  If not, see <http://www.gnu.org/licenses/>.

/**
 * English language strings for local_engage.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

defined('MOODLE_INTERNAL') || die();

$string['pluginname'] = 'Engage';
$string['settingsheading'] = 'Engage connection';
$string['baseurl'] = 'Engage base URL';
$string['baseurl_desc'] = 'The public address of your Engage install, for example https://engage.example.edu. It must be an origin only, without a path.';
$string['loginproviderid'] = 'Engage login provider id';
$string['loginproviderid_desc'] = 'Optional. The id (a UUID) of the Moodle login provider in Engage. When set, the Engage navigation link signs users in with their Moodle account; otherwise it opens the Engage home page.';
$string['shownav'] = 'Show Engage in navigation';
$string['shownav_desc'] = 'Add an "Engage" link to the primary navigation for signed-in users. It opens in a new tab.';
$string['navlabel'] = 'Engage';
$string['registerlink'] = 'Register Moodle with Engage';
$string['registerpage'] = 'Register Moodle with Engage';
$string['registerintro'] = 'Ask your Engage staff to create a registration invite, then paste the invite address below. Moodle\'s own LTI Advantage registration does the rest: no keys or URLs are copied by hand.';
$string['inviteurl'] = 'Engage registration invite URL';
$string['inviteurl_help'] = 'The single-use address that Engage staff created, for example https://engage.example.edu/lti/register/<token>/. It is not stored by this plugin.';
$string['startregistration'] = 'Start registration';
$string['invalidinvite'] = 'That is not a valid Engage registration invite address. It must be an https address whose path starts with /lti/register/.';
$string['invitehostmismatch'] = 'The invite address does not match the configured Engage base URL.';
$string['afterregistration'] = 'After registration';
$string['afterregistration_desc'] = 'Engage staff must approve the new registration in Engage first. Then: (1) activate the tool in Site administration > Plugins > Activity modules > External tool > Manage tools if Moodle left it pending; (2) set its launch container to "New window" and make it available in the activity chooser, either by hand or with the command below; (3) run the provisioning command to create the connector account.';
$string['finalizecommand'] = 'php local/engage/cli/finalize_registration.php --engage-url=https://engage.example.edu --activate';
$string['connectorrolename'] = 'Engage connector';
$string['connectorroledescription'] = 'Read-only account used by the Engage connector to read courses, enrolments, groups and cohorts. Created by local_engage.';
$string['oauthmanualsteps'] = 'local_oauth2 is not installed or has an unexpected table layout. Create the OAuth client by hand in Site administration > Server > OAuth2 Server > Manage OAuth clients: client id "engage", redirect URI {$a}, scopes "openid profile email", and tick "Require PKCE". Then put the client secret into the Engage environment variable named in the Engage login provider.';
