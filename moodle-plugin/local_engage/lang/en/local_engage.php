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

$string['afterregistration'] = 'After registration';
$string['afterregistration_desc'] = 'Engage staff must approve the new registration in Engage first. Then: (1) activate the tool in Site administration > Plugins > Activity modules > External tool > Manage tools if Moodle left it pending; (2) set its launch container to "New window" and make it available in the activity chooser, either by hand or with the command below; (3) run the provisioning command to create the connector account.';
$string['baseurl'] = 'Engage base URL';
$string['baseurl_desc'] = 'The public address of your Engage install, for example https://engage.example.edu. It must be an origin only, without a path.';
$string['checkagain'] = 'Check again';
$string['connect'] = 'Connect';
$string['connectintro'] = 'Connect this Moodle site to Engage without any shell access: paste the registration invite from Engage staff, let Moodle register itself, then finish the setup. Engage staff must approve the registration once.';
$string['connectorroledescription'] = 'Read-only account used by the Engage connector to read courses, enrolments, groups and cohorts. Created by local_engage.';
$string['connectorrolename'] = 'Engage connector';
$string['connectoruserexists'] = 'A user named "engage_connector" already exists but was not created by local_engage. Refusing to give it the connector role: someone else may control it. Delete or rename it, or re-run with --adopt-existing to take it over (its password is replaced).';
$string['connectoruserhasroles'] = 'The existing "engage_connector" user holds other role assignments, so it cannot be adopted. Remove them or delete the account.';
$string['connecttitle'] = 'Connect to Engage';
$string['disconnect'] = 'Disconnect';
$string['disconnected_notified'] = 'Disconnected. Engage turned off the sign-in provider and connector for this site. Engage still holds the registration.';
$string['disconnectedmanual'] = 'The connector web service token was revoked, but Engage could not be told. Ask Engage staff to disable the sign-in provider and connector for this site there.';
$string['finalizecommand'] = 'php local/engage/cli/finalize_registration.php --engage-url=https://engage.example.edu --activate';
$string['finishsetup'] = 'Finish setup';
$string['invalidinvite'] = 'That is not a valid Engage registration invite address. It must be an https address, or an http address when the Engage base URL is http, and its path must start with /lti/register/.';
$string['invitehostmismatch'] = 'The invite address does not match the configured Engage base URL.';
$string['inviteurl'] = 'Engage registration invite URL';
$string['inviteurl_help'] = 'The single-use address that Engage staff created, for example https://engage.example.edu/lti/register/<token>/. It is not stored by this plugin.';
$string['iprestriction'] = 'Restrict the token to these addresses (optional)';
$string['iprestriction_desc'] = 'Comma-separated IP addresses or CIDR ranges, normally the address Engage calls from. Without it, anyone holding the token can use it from anywhere.';
$string['iprestrictioninvalid'] = 'The address restriction must be a comma-separated list of IP addresses or CIDR ranges.';
$string['loginproviderid'] = 'Engage login provider id';
$string['loginproviderid_desc'] = 'Optional. The id (a UUID) of the Moodle login provider in Engage. When set, the Engage navigation link signs users in with their Moodle account; otherwise it opens the Engage home page.';
$string['navlabel'] = 'Engage';
$string['noiprestrictionwarning'] = 'WARNING: the token has no IP restriction. Anyone who obtains it can use it from anywhere. Re-run with --ip-restriction=<Engage egress address> to restrict it.';
$string['oauthmanualsteps'] = 'local_oauth2 is not installed or has an unexpected table layout. Create the OAuth client by hand in Site administration > Server > OAuth2 Server > Manage OAuth clients: client id "engage", redirect URI {$a}, scopes "openid profile email", and tick "Require PKCE". Then put the client secret into the Engage environment variable named in the Engage login provider.';
$string['pluginname'] = 'Engage';
$string['privacy:metadata'] = 'The Engage plugin stores no local personal tables in Moodle. It lets the external Engage service read data from this site through web services; export and erasure of data stored in Engage are available in Engage under /me/settings or via the engage_erase_user and engage_forget_lms_user management commands.';
$string['privacy:metadata:engage'] = 'The Engage connector reads course, enrolment, group and cohort data from this site through web services and keeps a copy in Engage. Users can download or erase their Engage account data from /me/settings in Engage, and operators can run engage_erase_user or engage_forget_lms_user.';
$string['privacy:metadata:engage:cohorts'] = 'The members of the site cohorts that Engage staff chose to track.';
$string['privacy:metadata:engage:fullname'] = 'The full name of each enrolled user (Moodle always returns it).';
$string['privacy:metadata:engage:groups'] = 'The course groups each user belongs to.';
$string['privacy:metadata:engage:roles'] = 'The role shortnames of each user in each course.';
$string['privacy:metadata:engage:userid'] = 'The Moodle user id, used as the external user id.';
$string['privacy:metadata:engage:username'] = 'The username, when the connector account is allowed to read it.';
$string['push_bad_response'] = 'Engage answered with something unexpected. Check the Engage address and try again.';
$string['push_bad_signature'] = 'Engage could not verify the signature with this site\'s public key.';
$string['push_base_url_mismatch'] = 'Engage does not accept this site address for the registration (it must match the site that registered).';
$string['push_connected'] = 'Engage accepted the connection.';
$string['push_connector_conflict'] = 'Engage already has a different connector for this site. Ask Engage staff to resolve it.';
$string['push_expired'] = 'The signed request expired before Engage read it. Check that this server\'s clock is correct, then try again.';
$string['push_invalid_assertion'] = 'Engage could not read the signed request.';
$string['push_invalid_json'] = 'Engage could not read the request body.';
$string['push_invalid_payload'] = 'Engage refused the connection details.';
$string['push_jwks_unavailable'] = 'Engage could not fetch this site\'s public key. Check that Moodle\'s LTI key set address is reachable from Engage.';
$string['push_missing_assertion'] = 'Engage did not receive the signed request.';
$string['push_not_dynamic'] = 'This registration was not created by Dynamic Registration, so credentials cannot be sent. Register again with an invite.';
$string['push_not_ready'] = 'Moodle is not ready to send credentials. Register with Engage first (the tool, key and connector token must exist).';
$string['push_pending_approval'] = 'Waiting for approval: Engage staff have not approved this registration yet, or it is disabled. Ask them to approve it, then press "Check again".';
$string['push_provision_failed'] = 'The connector account could not be set up';
$string['push_rate_limited'] = 'Engage received too many attempts. Wait a minute and try again.';
$string['push_replayed'] = 'Engage refused a repeated request. Try again.';
$string['push_secrets_key_invalid'] = 'Engage cannot use its secrets key to store secrets. Ask the Engage administrator.';
$string['push_secrets_key_missing'] = 'Engage is not configured to store secrets (its secrets key is missing). Ask the Engage administrator.';
$string['push_too_large'] = 'The request was too large for Engage.';
$string['push_unknown'] = 'Engage refused the connection for an unknown reason.';
$string['push_unknown_registration'] = 'Engage does not know this registration. Register this site with a new invite.';
$string['push_unreachable'] = 'Moodle could not reach Engage. Check the Engage address and that Moodle is allowed to call it (Site administration > Security > HTTP security).';
$string['registerintro'] = 'Ask your Engage staff to create a registration invite, then paste the invite address below. Moodle\'s own LTI Advantage registration does the rest: no keys or URLs are copied by hand.';
$string['registerlink'] = 'Register Moodle with Engage';
$string['registerpage'] = 'Register Moodle with Engage';
$string['registrationdone'] = 'Engage has finished the registration step. Engage staff must now approve it. You can review the tool in <a href="{$a}">Manage tools</a>.';
$string['result_busy'] = 'Another setup operation is already running. Try again in a moment.';
$string['rotatecredentials'] = 'Rotate credentials';
$string['rotationwarning'] = 'NOTE: this run replaced the previous web service token{$a}. Engage stops syncing until its environment holds the new value.';
$string['settingsheading'] = 'Engage connection';
$string['shownav'] = 'Show Engage in navigation';
$string['shownav_desc'] = 'Add an "Engage" link to the primary navigation for signed-in users. It opens in a new tab.';
$string['startregistration'] = 'Start registration';
$string['state_connected'] = 'Connected. Engage holds the connector credentials.';
$string['state_error'] = 'The last attempt to send credentials to Engage failed.';
$string['state_notconfigured'] = 'Not connected. Paste the registration invite you received from Engage staff.';
$string['state_ready'] = 'Registered. Once Engage staff have approved the registration, press "Finish setup": Moodle activates the tool, creates the connector account and sends the credentials to Engage.';
$string['state_registrationstarted'] = 'Registration started. If Moodle\'s registration did not finish, paste the invite again.';
$string['state_waitingapproval'] = 'Waiting for approval by Engage staff. The credentials are ready and are sent as soon as the registration is approved.';
$string['task_retrypush'] = 'Retry sending credentials to Engage';
