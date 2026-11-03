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

namespace local_engage\privacy;

use core_privacy\local\metadata\collection;
use core_privacy\local\metadata\types\external_location;

/**
 * Tests for the privacy provider.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\privacy\provider
 */
#[\PHPUnit\Framework\Attributes\CoversClass(provider::class)]
final class provider_test extends \core_privacy\tests\provider_testcase {
    /**
     * The plugin declares the external Engage location with every field that is exported.
     */
    public function test_metadata_declares_external_location(): void {
        $collection = provider::get_metadata(new collection('local_engage'));
        $items = $collection->get_collection();
        $this->assertCount(1, $items);
        $item = reset($items);
        $this->assertInstanceOf(external_location::class, $item);
        $this->assertSame('engage', $item->get_name());
        $fields = array_keys($item->get_privacy_fields());
        sort($fields);
        $this->assertSame(['cohorts', 'fullname', 'groups', 'roles', 'userid', 'username'], $fields);
    }

    /**
     * Every privacy string the provider uses exists, and the plugin reports it stores no data of its own.
     */
    public function test_strings_exist_and_no_local_data(): void {
        $collection = provider::get_metadata(new collection('local_engage'));
        $manager = get_string_manager();
        foreach ($collection->get_collection() as $item) {
            $this->assertTrue($manager->string_exists($item->get_summary(), 'local_engage'));
            foreach ($item->get_privacy_fields() as $stringid) {
                $this->assertTrue($manager->string_exists($stringid, 'local_engage'));
            }
        }
        $this->assertTrue($manager->string_exists(provider::get_reason(), 'local_engage'));
        $this->assertTrue((new \core_privacy\manager())->component_is_compliant('local_engage'));
    }
}
