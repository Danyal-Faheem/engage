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

namespace local_engage\output;

use core\output\notification;
use html_writer;
use local_engage\connect_wizard;
use local_engage\push_result;
use moodle_url;

/**
 * Renders the body of the "Connect to Engage" page for the current wizard state.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class connect_page {
    /** @var connect_wizard The wizard. */
    private connect_wizard $wizard;

    /** @var moodle_url The page URL. */
    private moodle_url $url;

    /**
     * Create the renderer.
     *
     * @param connect_wizard $wizard The wizard.
     * @param moodle_url $url The page URL (the form target).
     */
    public function __construct(connect_wizard $wizard, moodle_url $url) {
        $this->wizard = $wizard;
        $this->url = $url;
    }

    /**
     * The language string that describes a push result, as HTML for a notification.
     *
     * Moodle renders notifications as HTML, so the detail (which comes from Engage, an external
     * server) is escaped here. Without this, markup such as links would reach the admin page.
     *
     * @param push_result $result The result.
     * @return string HTML: the language string, with the escaped server detail appended when there is one.
     */
    public static function describe(push_result $result): string {
        $text = get_string($result->get_string_identifier(), 'local_engage');
        if (!$result->is_success() && !$result->is_pending() && $result->detail !== '') {
            $text .= ' (' . s($result->detail) . ')';
        }
        return $text;
    }

    /**
     * Render the page body (everything between the heading and the footer).
     *
     * @param string|null $inviteerror A language string identifier for a rejected invite.
     * @return string HTML.
     */
    public function render(?string $inviteerror = null): string {
        global $OUTPUT;
        $state = $this->wizard->get_state();
        $out = html_writer::tag('p', get_string('connectintro', 'local_engage'));
        $out .= $OUTPUT->notification(
            get_string('state_' . $state, 'local_engage'),
            $state === connect_wizard::STATE_CONNECTED ? notification::NOTIFY_SUCCESS
                : ($state === connect_wizard::STATE_ERROR ? notification::NOTIFY_ERROR : notification::NOTIFY_INFO),
            false
        );
        $error = $this->wizard->get_last_error();
        if ($state === connect_wizard::STATE_ERROR && $error !== null) {
            $out .= $OUTPUT->notification(
                self::describe(new push_result($error['code'], 0, $error['detail'])),
                notification::NOTIFY_ERROR,
                false
            );
        }
        if ($inviteerror !== null) {
            $out .= $OUTPUT->notification(get_string($inviteerror, 'local_engage'), notification::NOTIFY_ERROR, false);
        }

        switch ($state) {
            case connect_wizard::STATE_NOT_CONFIGURED:
            case connect_wizard::STATE_REGISTRATION_STARTED:
                $out .= $this->invite_form();
                break;
            case connect_wizard::STATE_READY:
                $out .= $this->ip_form('finish', 'finishsetup', true);
                break;
            case connect_wizard::STATE_WAITING_APPROVAL:
                $out .= $this->button_form('retry', 'checkagain', true);
                $out .= $this->button_form('disconnect', 'disconnect');
                break;
            case connect_wizard::STATE_CONNECTED:
                $out .= $this->ip_form('rotate', 'rotatecredentials', false);
                $out .= $this->button_form('disconnect', 'disconnect');
                break;
            default:
                $out .= $this->button_form('retry', 'checkagain', true);
                $out .= $this->ip_form('finish', 'finishsetup', false);
                $out .= $this->button_form('disconnect', 'disconnect');
                break;
        }
        return $out;
    }

    /**
     * The paste-the-invite form.
     *
     * @return string HTML.
     */
    private function invite_form(): string {
        global $OUTPUT;
        $out = html_writer::start_tag('form', ['method' => 'post', 'action' => $this->url->out(false), 'class' => 'mb-4']);
        $out .= $this->hidden('connect');
        $out .= html_writer::tag('label', get_string('inviteurl', 'local_engage'), ['for' => 'local-engage-inviteurl']);
        $out .= $OUTPUT->help_icon('inviteurl', 'local_engage');
        $out .= html_writer::empty_tag('input', [
            'type' => 'url', 'id' => 'local-engage-inviteurl', 'name' => 'inviteurl', 'size' => 80,
            'class' => 'form-control mb-3', 'required' => 'required', 'autocomplete' => 'off', 'value' => '',
        ]);
        $out .= html_writer::empty_tag('input', [
            'type' => 'submit', 'class' => 'btn btn-primary', 'value' => get_string('connect', 'local_engage'),
        ]);
        $out .= html_writer::end_tag('form');
        return $out;
    }

    /**
     * A form with an optional token IP restriction field and one submit button.
     *
     * @param string $action The action name.
     * @param string $labelid The button label string identifier.
     * @param bool $primary Whether this is the primary button.
     * @return string HTML.
     */
    private function ip_form(string $action, string $labelid, bool $primary): string {
        $out = html_writer::start_tag('form', ['method' => 'post', 'action' => $this->url->out(false), 'class' => 'mb-4']);
        $out .= $this->hidden($action);
        $out .= html_writer::tag('label', get_string('iprestriction', 'local_engage'), ['for' => 'local-engage-ip-' . $action]);
        $out .= html_writer::empty_tag('input', [
            'type' => 'text', 'id' => 'local-engage-ip-' . $action, 'name' => 'iprestriction',
            'class' => 'form-control mb-1', 'autocomplete' => 'off', 'value' => '',
        ]);
        $out .= html_writer::tag('p', get_string('iprestriction_desc', 'local_engage'), ['class' => 'text-muted small']);
        $out .= html_writer::empty_tag('input', [
            'type' => 'submit', 'class' => 'btn ' . ($primary ? 'btn-primary' : 'btn-secondary'),
            'value' => get_string($labelid, 'local_engage'),
        ]);
        $out .= html_writer::end_tag('form');
        return $out;
    }

    /**
     * A form with only a submit button.
     *
     * @param string $action The action name.
     * @param string $labelid The button label string identifier.
     * @param bool $primary Whether this is the primary button.
     * @return string HTML.
     */
    private function button_form(string $action, string $labelid, bool $primary = false): string {
        $out = html_writer::start_tag('form', [
            'method' => 'post', 'action' => $this->url->out(false), 'class' => 'd-inline-block mr-2 mb-3',
        ]);
        $out .= $this->hidden($action);
        $out .= html_writer::empty_tag('input', [
            'type' => 'submit', 'class' => 'btn ' . ($primary ? 'btn-primary' : 'btn-secondary'),
            'value' => get_string($labelid, 'local_engage'),
        ]);
        $out .= html_writer::end_tag('form');
        return $out;
    }

    /**
     * The hidden sesskey and action fields.
     *
     * @param string $action The action name.
     * @return string HTML.
     */
    private function hidden(string $action): string {
        return html_writer::empty_tag('input', ['type' => 'hidden', 'name' => 'sesskey', 'value' => sesskey()])
            . html_writer::empty_tag('input', ['type' => 'hidden', 'name' => 'action', 'value' => $action]);
    }
}
