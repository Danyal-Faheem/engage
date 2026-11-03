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
 * English language strings for local_engage.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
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
$string['privacy:metadata'] = 'The Engage plugin stores no personal data in Moodle. It lets the external Engage service read data from this site through web services.';
$string['privacy:metadata:engage'] = 'The Engage connector reads course, enrolment, group and cohort data from this site through web services and keeps a copy in Engage.';
$string['privacy:metadata:engage:userid'] = 'The Moodle user id, used as the external user id.';
$string['privacy:metadata:engage:username'] = 'The username, when the connector account is allowed to read it.';
$string['privacy:metadata:engage:fullname'] = 'The full name of each enrolled user (Moodle always returns it).';
$string['privacy:metadata:engage:roles'] = 'The role shortnames of each user in each course.';
$string['privacy:metadata:engage:groups'] = 'The course groups each user belongs to.';
$string['privacy:metadata:engage:cohorts'] = 'The members of the site cohorts that Engage staff chose to track.';
$string['oauthmanualsteps'] = 'local_oauth2 is not installed or has an unexpected table layout. Create the OAuth client by hand in Site administration > Server > OAuth2 Server > Manage OAuth clients: client id "engage", redirect URI {$a}, scopes "openid profile email", and tick "Require PKCE". Then put the client secret into the Engage environment variable named in the Engage login provider.';
$string['connectoruserexists'] = 'A user named "engage_connector" already exists but was not created by local_engage. Refusing to give it the connector role: someone else may control it. Delete or rename it, or re-run with --adopt-existing to take it over (its password is replaced).';
$string['connectoruserhasroles'] = 'The existing "engage_connector" user holds other role assignments, so it cannot be adopted. Remove them or delete the account.';
$string['noiprestrictionwarning'] = 'WARNING: the token has no IP restriction. Anyone who obtains it can use it from anywhere. Re-run with --ip-restriction=<Engage egress address> to restrict it.';
$string['rotationwarning'] = 'NOTE: this run replaced the previous web service token{$a}. Engage stops syncing until its environment holds the new value.';
$string['registrationdone'] = 'Engage has finished the registration step. Engage staff must now approve it. You can review the tool in <a href="{$a}">Manage tools</a>.';
