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
 * Registration helper: hands an Engage invite URL to Moodle's own LTI Advantage registration.
 *
 * This page never implements Dynamic Registration itself. It validates the pasted invite
 * address and loads mod/lti/startltiadvregistration.php in a frame, which does the protocol work.
 * The invite address is single-use and is not stored.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

require_once(__DIR__ . '/../../config.php');
require_once($CFG->libdir . '/adminlib.php');

require_login();
$context = context_system::instance();
require_capability('moodle/site:config', $context);

$PAGE->set_context($context);
$PAGE->set_url(new moodle_url('/local/engage/register.php'));
$PAGE->set_title(get_string('registerpage', 'local_engage'));
$PAGE->set_heading(get_string('registerpage', 'local_engage'));

$error = null;
$starturl = null;
$invite = optional_param('inviteurl', '', PARAM_RAW_TRIMMED);
if ($invite !== '' && data_submitted()) {
    require_sesskey();
    $error = \local_engage\engage_config::validate_invite_url($invite);
    if ($error === null) {
        // Moodle's own flow builds the registration token and redirects to the invite address. It
        // is loaded in a frame on this page, as Moodle's Manage tools page does: Engage's
        // registration page frames only against Moodle's origin and tells its parent window when
        // it is done (org.imsglobal.lti.close), which only works inside a frame.
        $starturl = new moodle_url('/mod/lti/startltiadvregistration.php', [
            'url' => trim($invite),
            'sesskey' => sesskey(),
        ]);
    }
}

echo $OUTPUT->header();
if ($starturl !== null) {
    $toolsurl = new moodle_url('/mod/lti/toolconfigure.php');
    echo html_writer::tag('div', get_string('registrationdone', 'local_engage', $toolsurl->out(false)), [
        'id' => 'local-engage-done', 'class' => 'alert alert-success d-none', 'role' => 'status',
    ]);
    echo html_writer::tag('iframe', '', [
        'id' => 'local-engage-registration', 'src' => $starturl->out(false), 'class' => 'w-100 border rounded',
        'style' => 'height: 36rem;', 'title' => get_string('registerpage', 'local_engage'),
    ]);
    $PAGE->requires->js_amd_inline("
        window.addEventListener('message', function(event) {
            var frame = document.getElementById('local-engage-registration');
            if (!frame || event.source !== frame.contentWindow || !event.data
                    || event.data.subject !== 'org.imsglobal.lti.close') {
                return;
            }
            frame.classList.add('d-none');
            document.getElementById('local-engage-done').classList.remove('d-none');
        });
    ");
} else {
    echo $OUTPUT->notification(get_string('registerintro', 'local_engage'), \core\output\notification::NOTIFY_INFO);
    if ($error !== null) {
        echo $OUTPUT->notification(get_string($error, 'local_engage'), \core\output\notification::NOTIFY_ERROR);
    }
    echo html_writer::start_tag('form', ['method' => 'post', 'action' => $PAGE->url->out(false)]);
    echo html_writer::empty_tag('input', ['type' => 'hidden', 'name' => 'sesskey', 'value' => sesskey()]);
    echo html_writer::tag('label', get_string('inviteurl', 'local_engage'), ['for' => 'local-engage-inviteurl']);
    echo $OUTPUT->help_icon('inviteurl', 'local_engage');
    echo html_writer::empty_tag('input', [
        'type' => 'url', 'id' => 'local-engage-inviteurl', 'name' => 'inviteurl', 'size' => 80,
        'class' => 'form-control mb-3', 'required' => 'required', 'autocomplete' => 'off',
        'value' => '',
    ]);
    echo html_writer::empty_tag('input', [
        'type' => 'submit', 'class' => 'btn btn-primary', 'value' => get_string('startregistration', 'local_engage'),
    ]);
    echo html_writer::end_tag('form');
}

echo $OUTPUT->heading(get_string('afterregistration', 'local_engage'), 3, 'mt-4');
echo html_writer::tag('p', get_string('afterregistration_desc', 'local_engage'));
echo html_writer::tag('pre', s(get_string('finalizecommand', 'local_engage')));
echo $OUTPUT->footer();
