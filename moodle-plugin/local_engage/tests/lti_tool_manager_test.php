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

#[\PHPUnit\Framework\Attributes\CoversClass(lti_tool_manager::class)]
/**
 * Tests for Engage LTI 1.3 tool type lookup and configuration.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\lti_tool_manager
 */
final class lti_tool_manager_test extends \advanced_testcase {
    /**
     * Insert a synthetic LTI 1.3 tool type record for testing.
     *
     * @param string $baseurl The tool base URL.
     * @param int $state The LTI_TOOL_STATE_* constant.
     * @param string $clientid The client id.
     * @return int The inserted lti_types id.
     */
    private function create_lti_type(string $baseurl, int $state, string $clientid = 'client-1'): int {
        global $DB;
        $id = $DB->insert_record('lti_types', (object) [
            'name' => 'T',
            'baseurl' => $baseurl,
            'tooldomain' => 'x',
            'state' => $state,
            'course' => get_site()->id,
            'coursevisible' => LTI_COURSEVISIBLE_PRECONFIGURED,
            'ltiversion' => LTI_VERSION_1P3,
            'clientid' => $clientid,
            'createdby' => 2,
            'timecreated' => time(),
            'timemodified' => time(),
        ]);
        $DB->insert_record('lti_types_config', (object) [
            'typeid' => $id,
            'name' => 'launchcontainer',
            'value' => LTI_LAUNCH_CONTAINER_EMBED_NO_BLOCKS,
        ]);
        return (int) $id;
    }

    /**
     * Only tools registered from the Engage origin are configured or activated, compared by origin.
     */
    public function test_configure_and_activate_types_match_by_origin(): void {
        global $CFG, $DB;
        $this->resetAfterTest();
        require_once($CFG->dirroot . '/mod/lti/locallib.php');

        $engage = $this->create_lti_type(
            'https://engage.example.edu/lti/launch/',
            LTI_TOOL_STATE_PENDING,
            'client-engage'
        );
        $lookalike = $this->create_lti_type(
            'https://engage.example.edu.attacker.io/lti/launch/',
            LTI_TOOL_STATE_PENDING,
            'client-lookalike'
        );

        $this->assertSame([$engage], lti_tool_manager::configure_types('https://engage.example.edu'));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_WINDOW,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $engage, 'name' => 'launchcontainer'])
        );
        $this->assertEquals(LTI_COURSEVISIBLE_ACTIVITYCHOOSER, $DB->get_field('lti_types', 'coursevisible', ['id' => $engage]));
        // Activation is opt-in via activate_and_configure_types().
        $this->assertEquals(LTI_TOOL_STATE_PENDING, $DB->get_field('lti_types', 'state', ['id' => $engage]));
        $this->assertEquals(LTI_COURSEVISIBLE_PRECONFIGURED, $DB->get_field('lti_types', 'coursevisible', ['id' => $lookalike]));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_EMBED_NO_BLOCKS,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $lookalike, 'name' => 'launchcontainer'])
        );

        // Idempotent, and activate_and_configure_types moves pending tools to configured.
        $this->assertSame([$engage], lti_tool_manager::activate_and_configure_types('https://engage.example.edu'));
        $this->assertEquals(LTI_TOOL_STATE_CONFIGURED, $DB->get_field('lti_types', 'state', ['id' => $engage]));
        $this->assertSame([], lti_tool_manager::configure_types('https://nobody.example.edu'));
        $this->assertSame([], lti_tool_manager::activate_and_configure_types('https://nobody.example.edu'));

        // A tool without a pre-existing launchcontainer config row gets one inserted.
        $withoutconfig = $this->create_lti_type(
            'https://no-config.example.edu/lti/launch/',
            LTI_TOOL_STATE_PENDING,
            'client-noconfig'
        );
        $DB->delete_records('lti_types_config', ['typeid' => $withoutconfig, 'name' => 'launchcontainer']);
        $this->assertSame([$withoutconfig], lti_tool_manager::configure_types('https://no-config.example.edu'));
        $this->assertEquals(
            LTI_LAUNCH_CONTAINER_WINDOW,
            $DB->get_field('lti_types_config', 'value', ['typeid' => $withoutconfig, 'name' => 'launchcontainer'])
        );
    }

    /**
     * Find type returns the newest non-rejected tool with a client id for the origin.
     */
    public function test_find_types_and_find_type(): void {
        global $CFG;
        $this->resetAfterTest();
        require_once($CFG->dirroot . '/mod/lti/locallib.php');

        $older = $this->create_lti_type('https://engage.example.edu/lti/launch/', LTI_TOOL_STATE_PENDING, 'client-old');
        $rejected = $this->create_lti_type('https://engage.example.edu/lti/launch/', LTI_TOOL_STATE_REJECTED, 'client-rej');
        $noclient = $this->create_lti_type('https://engage.example.edu/lti/launch/', LTI_TOOL_STATE_PENDING, '');
        $this->create_lti_type('https://other.example.edu/lti/launch/', LTI_TOOL_STATE_CONFIGURED, 'client-other');

        $all = lti_tool_manager::find_types('https://engage.example.edu');
        $this->assertSame([$noclient, $rejected, $older], array_keys($all));

        $chosen = lti_tool_manager::find_type('https://engage.example.edu');
        $this->assertNotNull($chosen);
        $this->assertSame($older, (int) $chosen->id);
        $this->assertNull(lti_tool_manager::find_type('https://nobody.example.edu'));
    }
}
