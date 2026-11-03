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

#[\PHPUnit\Framework\Attributes\CoversClass(hook_callbacks::class)]
/**
 * Tests for the navigation hook callbacks.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\hook_callbacks
 */
final class hook_callbacks_test extends \advanced_testcase {
    /**
     * Run the primary navigation hook and return the Engage node, if any.
     *
     * @return \navigation_node|null
     */
    private function run_primary_extend(): ?\navigation_node {
        global $PAGE;
        $PAGE->set_url('/');
        $primary = new \core\navigation\views\primary($PAGE);
        $hook = new \core\hook\navigation\primary_extend($primary);
        hook_callbacks::primary_extend($hook);
        $node = $primary->find(hook_callbacks::NODE_KEY, null);
        return $node ?: null;
    }

    /**
     * Configure the plugin for the link to show.
     *
     * @param string $providerid Optional provider UUID.
     */
    private function configure(string $providerid = ''): void {
        set_config('baseurl', 'https://engage.example.edu', 'local_engage');
        set_config('shownav', 1, 'local_engage');
        set_config('loginproviderid', $providerid, 'local_engage');
    }

    /**
     * Nothing is added for guests, anonymous users, a disabled toggle or a missing base URL.
     */
    public function test_no_node_when_not_applicable(): void {
        $this->resetAfterTest();
        $this->configure();

        $this->setUser(0);
        $this->assertNull($this->run_primary_extend());
        $this->setGuestUser();
        $this->assertNull($this->run_primary_extend());

        $this->setUser($this->getDataGenerator()->create_user());
        set_config('shownav', 0, 'local_engage');
        $this->assertNull($this->run_primary_extend());
        $this->configure();
        set_config('baseurl', '', 'local_engage');
        $this->assertNull($this->run_primary_extend());
        set_config('baseurl', 'https://engage.example.edu/with/path', 'local_engage');
        $this->assertNull($this->run_primary_extend());
    }

    /**
     * Without a provider the link opens Engage's home page.
     */
    public function test_node_points_to_home_without_provider(): void {
        $this->resetAfterTest();
        $this->configure();
        $this->setUser($this->getDataGenerator()->create_user());

        $node = $this->run_primary_extend();
        $this->assertNotNull($node);
        $this->assertSame('https://engage.example.edu/', $node->action->out(false));
        $this->assertSame(get_string('navlabel', 'local_engage'), (string) $node->text);
    }

    /**
     * With a provider the link starts the Moodle sign-in flow in Engage.
     */
    public function test_node_points_to_provider_login(): void {
        $this->resetAfterTest();
        $provider = '0f8fad5b-d9cb-469f-a165-70867728950e';
        $this->configure($provider);
        $this->setUser($this->getDataGenerator()->create_user());

        $node = $this->run_primary_extend();
        $this->assertNotNull($node);
        $this->assertSame(
            "https://engage.example.edu/auth/login/$provider/?next=%2F",
            $node->action->out(false)
        );
    }

    /**
     * An invalid provider id is ignored rather than put into the link.
     */
    public function test_invalid_provider_id_is_ignored(): void {
        $this->resetAfterTest();
        $this->configure('../../evil');
        $this->setUser($this->getDataGenerator()->create_user());
        $this->assertSame('https://engage.example.edu/', hook_callbacks::get_link()->out(false));
    }

    /**
     * The footer hook loads a handler that opens exactly the Engage link in a new tab.
     */
    public function test_footer_registers_new_tab_handler(): void {
        global $PAGE;
        $this->resetAfterTest();
        $this->configure();
        $this->setUser($this->getDataGenerator()->create_user());
        $PAGE->set_url('/');

        $hook = new \core\hook\output\before_footer_html_generation($PAGE->get_renderer('core'));
        hook_callbacks::before_footer($hook);
        $code = $PAGE->requires->get_end_code();
        $this->assertStringContainsString("window.open(engageHref, '_blank', 'noopener,noreferrer')", $code);
        $this->assertStringContainsString('https:\/\/engage.example.edu\/', $code);
    }

    /**
     * The footer hook adds nothing when the link is not shown.
     */
    public function test_footer_adds_nothing_when_hidden(): void {
        global $PAGE;
        $this->resetAfterTest();
        $this->setUser($this->getDataGenerator()->create_user());
        $PAGE->set_url('/');
        $hook = new \core\hook\output\before_footer_html_generation($PAGE->get_renderer('core'));
        hook_callbacks::before_footer($hook);
        $this->assertStringNotContainsString('engageHref', $PAGE->requires->get_end_code());
    }
}
