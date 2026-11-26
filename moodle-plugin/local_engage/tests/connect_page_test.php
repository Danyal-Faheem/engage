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

#[\PHPUnit\Framework\Attributes\CoversClass(\local_engage\output\connect_page::class)]
/**
 * Tests that the connect page escapes the detail it shows from Engage.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\output\connect_page
 */
final class connect_page_test extends \advanced_testcase {
    /** @var string A detail that would put a script on the page if it were not escaped. */
    private const SCRIPT_DETAIL = '<script>alert(1)</script>';

    /** @var string The escaped form of SCRIPT_DETAIL. */
    private const SCRIPT_ESCAPED = '&lt;script&gt;alert(1)&lt;/script&gt;';

    /** @var string A detail with a link, which Moodle's HTML purifier keeps when it is not escaped. */
    private const LINK_DETAIL = '<a href="https://evil.example/">click</a>';

    /**
     * Store an error the way the wizard records a failed push, then render the connect page.
     *
     * @param string $detail The detail that Engage sent.
     * @return string The page HTML.
     */
    private function render_error(string $detail): string {
        global $PAGE;
        $this->setAdminUser();
        $PAGE->set_url('/local/engage/connect.php');
        $PAGE->set_context(\context_system::instance());
        set_config('wizardstate', connect_wizard::STATE_ERROR, 'local_engage');
        set_config('lasterror', 'bad_signature', 'local_engage');
        set_config('lasterrordetail', $detail, 'local_engage');
        $page = new \local_engage\output\connect_page(
            new connect_wizard(),
            new \moodle_url('/local/engage/connect.php')
        );
        return $page->render();
    }

    /**
     * An Engage detail that holds a script is shown as text, and the raw tag never reaches the page.
     */
    public function test_engage_detail_is_escaped(): void {
        $this->resetAfterTest();
        $html = $this->render_error(self::SCRIPT_DETAIL);
        $this->assertStringContainsString(self::SCRIPT_ESCAPED, $html);
        $this->assertStringNotContainsString(self::SCRIPT_DETAIL, $html);
    }

    /**
     * An Engage detail that holds a link is shown as text, not as a link.
     */
    public function test_engage_link_is_shown_as_text(): void {
        $this->resetAfterTest();
        $html = $this->render_error(self::LINK_DETAIL);
        $this->assertStringContainsString('&lt;a href', $html);
        $this->assertStringNotContainsString('<a href="https://evil.example', $html);
    }

    /**
     * Wizard action forms disable submit controls on submit to prevent duplicate mutations.
     */
    public function test_action_forms_include_double_submit_guard(): void {
        global $PAGE;
        $this->resetAfterTest();
        $this->setAdminUser();
        $PAGE->set_url('/local/engage/connect.php');
        $PAGE->set_context(\context_system::instance());

        $page = new \local_engage\output\connect_page(
            new connect_wizard(),
            new \moodle_url('/local/engage/connect.php')
        );
        $notconfiguredhtml = $page->render();
        $this->assertStringContainsString('onsubmit="', $notconfiguredhtml);
        $this->assertStringContainsString('b.disabled=true', $notconfiguredhtml);

        $errorhtml = $this->render_error('boom');
        $this->assertGreaterThanOrEqual(3, substr_count($errorhtml, 'b.disabled=true'));
    }
}
