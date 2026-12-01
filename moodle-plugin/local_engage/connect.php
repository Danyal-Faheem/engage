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
 * Connect to Engage: the administrator's setup wizard.
 *
 * This script only checks access, reads the request and hands over to
 * {@see \local_engage\connect_wizard}. Every POST needs a valid sesskey.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

use core\output\notification;
use local_engage\connect_wizard;
use local_engage\output\connect_page;

require_once(__DIR__ . '/../../config.php');
require_once($CFG->libdir . '/adminlib.php');

admin_externalpage_setup('local_engage_connect');

$url = new moodle_url('/local/engage/connect.php');
$PAGE->set_url($url);

$wizard = new connect_wizard();
$action = optional_param('action', '', PARAM_ALPHA);
$inviteerror = null;
$starturl = null;

if ($action !== '' && data_submitted()) {
    require_sesskey();
    $ip = trim(optional_param('iprestriction', '', PARAM_RAW_TRIMMED));
    if (in_array($action, ['finish', 'rotate'], true) && !\local_engage\provisioner::is_valid_ip_restriction($ip)) {
        redirect($url, get_string('iprestrictioninvalid', 'local_engage'), null, notification::NOTIFY_ERROR);
    }
    switch ($action) {
        case 'connect':
            $invite = required_param('inviteurl', PARAM_RAW_TRIMMED);
            $inviteerror = $wizard->start_registration($invite);
            if ($inviteerror === null) {
                $starturl = connect_wizard::registration_start_url($invite);
            }
            break;
        case 'finish':
        case 'rotate':
        case 'retry':
            $result = $action === 'finish' ? $wizard->finish_setup($ip)
                : ($action === 'rotate' ? $wizard->rotate($ip) : $wizard->retry_push());
            redirect(
                $url,
                connect_page::describe($result),
                null,
                $result->is_success() ? notification::NOTIFY_SUCCESS
                    : ($result->is_pending() ? notification::NOTIFY_INFO : notification::NOTIFY_ERROR)
            );
            break;
        case 'disconnect':
            try {
                $wizard->disconnect();
                $notice = $wizard->disconnect_notified_engage() ? 'disconnected_notified' : 'disconnectedmanual';
                redirect($url, get_string($notice, 'local_engage'), null, notification::NOTIFY_SUCCESS);
            } catch (\moodle_exception $exception) {
                if ($exception->errorcode !== 'result_busy') {
                    throw $exception;
                }
                redirect($url, get_string('result_busy', 'local_engage'), null, notification::NOTIFY_ERROR);
            }
            break;
    }
}

echo $OUTPUT->header();
if ($starturl !== null) {
    // Moodle's own Dynamic Registration runs in a frame, as on its Manage tools page: Engage's
    // registration page tells its parent window when it is done (org.imsglobal.lti.close).
    echo html_writer::tag('iframe', '', [
        'id' => 'local-engage-registration', 'src' => $starturl->out(false), 'class' => 'w-100 border rounded',
        'style' => 'height: 36rem;', 'title' => get_string('connecttitle', 'local_engage'),
    ]);
    $PAGE->requires->js_amd_inline("
        window.addEventListener('message', function(event) {
            var frame = document.getElementById('local-engage-registration');
            if (!frame || event.source !== frame.contentWindow || !event.data
                    || event.data.subject !== 'org.imsglobal.lti.close') {
                return;
            }
            window.location.assign(" . json_encode($url->out(false)) . ");
        });
    ");
} else {
    echo (new connect_page($wizard, $url))->render($inviteerror);
}
echo $OUTPUT->footer();
