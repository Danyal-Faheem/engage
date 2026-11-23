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

#[\PHPUnit\Framework\Attributes\CoversClass(engage_config::class)]
/**
 * Tests for the Engage settings helper.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\engage_config
 */
final class engage_config_test extends \advanced_testcase {
    /**
     * Origins are normalised and anything that is not a bare origin is refused.
     *
     * @dataProvider origin_provider
     * @param string $input Candidate URL.
     * @param string|null $expected Expected origin.
     */
    #[\PHPUnit\Framework\Attributes\DataProvider('origin_provider')]
    public function test_normalise_origin(string $input, ?string $expected): void {
        $this->assertSame($expected, engage_config::normalise_origin($input));
    }

    /**
     * Origin cases.
     *
     * @return array
     */
    public static function origin_provider(): array {
        return [
            'https' => ['https://Engage.Example.edu/', 'https://engage.example.edu'],
            'uppercase_scheme' => ['  HTTPS://Engage.Example.edu  ', 'https://engage.example.edu'],
            'port' => ['http://localhost:8010', 'http://localhost:8010'],
            'path' => ['https://engage.example.edu/app', null],
            'credentials' => ['https://user:pw@engage.example.edu', null],
            'query' => ['https://engage.example.edu/?a=1', null],
            'fragment' => ['https://engage.example.edu/#section', null],
            'scheme' => ['ftp://engage.example.edu', null],
            'empty' => ['', null],
            'garbage' => ['not a url', null],
        ];
    }

    /**
     * Invite URLs must be Engage registration paths on the configured origin.
     */
    public function test_validate_invite_url(): void {
        $this->resetAfterTest();
        $token = str_repeat('a', 43);
        $this->assertNull(engage_config::validate_invite_url("https://engage.example.edu/lti/register/$token/"));
        $this->assertSame('invalidinvite', engage_config::validate_invite_url("http://engage.example.edu/lti/register/$token/"));
        $this->assertSame('invalidinvite', engage_config::validate_invite_url("https://engage.example.edu/other/$token/"));
        $withquery = "https://engage.example.edu/lti/register/$token/?x=1";
        $this->assertSame('invalidinvite', engage_config::validate_invite_url($withquery));
        $withfragment = "https://engage.example.edu/lti/register/$token/#frag";
        $this->assertSame('invalidinvite', engage_config::validate_invite_url($withfragment));
        $withcreds = "https://u:p@engage.example.edu/lti/register/$token/";
        $this->assertSame('invalidinvite', engage_config::validate_invite_url($withcreds));
        $short = 'https://engage.example.edu/lti/register/short/';
        $this->assertSame('invalidinvite', engage_config::validate_invite_url($short));

        set_config('baseurl', 'https://engage.example.edu', 'local_engage');
        $this->assertNull(engage_config::validate_invite_url("https://engage.example.edu/lti/register/$token/"));
        $this->assertSame(
            'invalidinvite',
            engage_config::validate_invite_url("http://engage.example.edu.attacker.io/lti/register/$token/")
        );
        $this->assertSame(
            'invalidinvite',
            engage_config::validate_invite_url("https://engage.example.edu.attacker.io/other/$token/")
        );
        $this->assertSame(
            'invitehostmismatch',
            engage_config::validate_invite_url("https://engage.example.edu.attacker.io/lti/register/$token/")
        );

        // Plain http is allowed only when the configured base URL is http, and non-http(s) stays refused.
        set_config('baseurl', 'http://localhost:8010', 'local_engage');
        $this->assertNull(engage_config::validate_invite_url("http://localhost:8010/lti/register/$token/"));
        $this->assertSame(
            'invalidinvite',
            engage_config::validate_invite_url("ftp://localhost:8010/lti/register/$token/")
        );
        $this->assertSame(
            'invitehostmismatch',
            engage_config::validate_invite_url("http://other.example.edu/lti/register/$token/")
        );
    }

    /**
     * Only UUIDs are accepted as provider ids.
     */
    public function test_provider_id(): void {
        $this->resetAfterTest();
        $this->assertNull(engage_config::get_provider_id());
        set_config('loginproviderid', 'not-a-uuid', 'local_engage');
        $this->assertNull(engage_config::get_provider_id());
        set_config('loginproviderid', '0F8FAD5B-D9CB-469F-A165-70867728950E', 'local_engage');
        $this->assertSame('0f8fad5b-d9cb-469f-a165-70867728950e', engage_config::get_provider_id());
    }
}
