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

#[\PHPUnit\Framework\Attributes\CoversClass(oauth_client_manager::class)]
/**
 * Tests for Engage OAuth client management in local_oauth2.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\oauth_client_manager
 */
final class oauth_client_manager_test extends \advanced_testcase {
    /**
     * Redirect URIs normalise the login provider UUID to lower-case.
     */
    public function test_redirect_uri(): void {
        $uri = oauth_client_manager::redirect_uri(
            'https://engage.example.edu',
            '0F8FAD5B-D9CB-469F-A165-70867728950E'
        );
        $this->assertSame('https://engage.example.edu/auth/callback/0f8fad5b-d9cb-469f-a165-70867728950e/', $uri);
        $this->assertSame(48, strlen(oauth_client_manager::generate_secret()));
    }

    /**
     * The OAuth client is created with PKCE and a rotated secret when local_oauth2 is present, and reported otherwise.
     */
    public function test_provision_read_and_update_client(): void {
        global $DB;
        $this->resetAfterTest();
        $uri = oauth_client_manager::redirect_uri(
            'https://engage.example.edu',
            '0F8FAD5B-D9CB-469F-A165-70867728950E'
        );

        $options = [
            'oauth' => true,
            'engageOrigin' => 'https://engage.example.edu',
            'providerId' => '0f8fad5b-d9cb-469f-a165-70867728950e',
        ];
        $first = provisioner::provision($options);
        if (!oauth_client_manager::is_available()) {
            $this->assertNull($first['login_provider']);
            $this->assertNotEmpty($first['notes']);
            $this->assertContains(get_string('oauthmanualsteps', 'local_engage', $uri), $first['notes']);
            $this->assertNull(oauth_client_manager::provision_client($uri));
            $this->assertNull(oauth_client_manager::read_client());
            $this->assertFalse(oauth_client_manager::update_redirect_uri($uri));
            $this->assertFalse(oauth_client_manager::delete_client());
            return;
        }

        $second = provisioner::provision($options);
        $this->assertSame(oauth_client_manager::OAUTH_CLIENT_ID, $second['login_provider']['client_id']);
        $this->assertNotSame($first['login_provider']['client_secret'], $second['login_provider']['client_secret']);

        $read = oauth_client_manager::read_client();
        $this->assertSame($second['login_provider'], $read);

        $rows = $DB->get_records('local_oauth2_client', ['client_id' => oauth_client_manager::OAUTH_CLIENT_ID]);
        $this->assertCount(1, $rows);
        $row = reset($rows);
        $this->assertEquals(1, $row->require_pkce);
        $this->assertSame($uri, $row->redirect_uri);
        $this->assertSame(oauth_client_manager::OAUTH_SCOPE, $row->scope);

        $updateduri = oauth_client_manager::redirect_uri(
            'https://engage.example.edu',
            '123e4567-e89b-12d3-a456-426614174000'
        );
        $this->assertTrue(oauth_client_manager::update_redirect_uri($updateduri));
        $this->assertSame(
            $updateduri,
            $DB->get_field('local_oauth2_client', 'redirect_uri', ['client_id' => oauth_client_manager::OAUTH_CLIENT_ID])
        );

        $this->assertTrue(oauth_client_manager::delete_client());
        $this->assertFalse(oauth_client_manager::delete_client());
        $this->assertNull(oauth_client_manager::read_client());
    }
}
