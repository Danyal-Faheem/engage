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

namespace local_engage;

/**
 * Adds the Engage link to Moodle's primary navigation and makes it open in a new tab.
 *
 * Server-side node attributes such as target=_blank do not survive Moodle's primary navigation
 * rendering on 4.5 or 5.3 (7.0 spike), so a small delegated click handler opens the exact link
 * in a new tab. Without JavaScript, or before the handler loads, the link opens in the same tab.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class hook_callbacks {
    /** @var string Key of the navigation node. */
    public const NODE_KEY = 'local_engage';

    /**
     * The address the navigation link points to, or null when the link must not be shown.
     *
     * The link is shown only to signed-in, non-guest users when the toggle is on and the Engage
     * base URL is configured. With a login provider id it starts the Moodle sign-in flow in
     * Engage, otherwise it opens Engage's home page.
     *
     * @return \moodle_url|null
     */
    public static function get_link(): ?\moodle_url {
        if (!isloggedin() || isguestuser()) {
            return null;
        }
        if (!get_config('local_engage', 'shownav')) {
            return null;
        }
        $base = engage_config::get_base_url();
        if ($base === null) {
            return null;
        }
        $providerid = engage_config::get_provider_id();
        if ($providerid !== null) {
            return new \moodle_url($base . '/auth/login/' . $providerid . '/', ['next' => '/']);
        }
        return new \moodle_url($base . '/');
    }

    /**
     * Add the Engage node to the primary navigation.
     *
     * @param \core\hook\navigation\primary_extend $hook The hook.
     */
    public static function primary_extend(\core\hook\navigation\primary_extend $hook): void {
        $link = self::get_link();
        if ($link === null) {
            return;
        }
        $hook->get_primaryview()->add(
            get_string('navlabel', 'local_engage'),
            $link,
            \navigation_node::TYPE_CUSTOM,
            null,
            self::NODE_KEY
        );
    }

    /**
     * Load the click handler that opens the Engage link in a new tab.
     *
     * @param \core\hook\output\before_footer_html_generation $hook The hook.
     */
    public static function before_footer(\core\hook\output\before_footer_html_generation $hook): void {
        global $PAGE;
        $link = self::get_link();
        if ($link === null) {
            return;
        }
        $href = json_encode($link->out(false), JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT);
        // Delegated, capture-phase handler: independent of the more-menu rebuilding the DOM. The
        // link is matched by its exact address. Modified clicks keep their native behaviour.
        $PAGE->requires->js_amd_inline(
            "require([], function() { var engageHref = $href;"
            . " document.addEventListener('click', function(e) {"
            . " var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;"
            . " if (!a || a.href !== engageHref || e.defaultPrevented || e.button !== 0"
            . " || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) { return; }"
            . " e.preventDefault(); window.open(engageHref, '_blank', 'noopener,noreferrer'); }, true); });"
        );
    }
}
