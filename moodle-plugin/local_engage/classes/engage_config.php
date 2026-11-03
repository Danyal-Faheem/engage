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
 * Reads and validates the plugin's Engage connection settings.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class engage_config {
    /** @var string Path prefix of an Engage Dynamic Registration invite. */
    public const INVITE_PATH_PREFIX = '/lti/register/';

    /**
     * Normalise an Engage base URL to its origin.
     *
     * Only an http(s) origin (scheme, host, optional port) is accepted: no credentials, path,
     * query or fragment. Plain http is accepted so that a local development Engage works.
     *
     * @param string $url The candidate URL.
     * @return string|null The origin without trailing slash, or null if the URL is not acceptable.
     */
    public static function normalise_origin(string $url): ?string {
        $parts = parse_url(trim($url));
        if ($parts === false || empty($parts['scheme']) || empty($parts['host'])) {
            return null;
        }
        $scheme = strtolower($parts['scheme']);
        if (!in_array($scheme, ['http', 'https'], true)) {
            return null;
        }
        if (isset($parts['user']) || isset($parts['pass']) || isset($parts['query']) || isset($parts['fragment'])) {
            return null;
        }
        if (isset($parts['path']) && $parts['path'] !== '' && $parts['path'] !== '/') {
            return null;
        }
        $origin = $scheme . '://' . strtolower($parts['host']);
        if (isset($parts['port'])) {
            $origin .= ':' . (int) $parts['port'];
        }
        return $origin;
    }

    /**
     * The configured Engage origin.
     *
     * @return string|null The origin, or null when unset or invalid.
     */
    public static function get_base_url(): ?string {
        $configured = get_config('local_engage', 'baseurl');
        if (!is_string($configured) || $configured === '') {
            return null;
        }
        return self::normalise_origin($configured);
    }

    /**
     * The configured Engage login provider id (a UUID), if any.
     *
     * @return string|null Lower-case UUID, or null.
     */
    public static function get_provider_id(): ?string {
        $configured = get_config('local_engage', 'loginproviderid');
        if (!is_string($configured) || !self::is_uuid(trim($configured))) {
            return null;
        }
        return strtolower(trim($configured));
    }

    /**
     * Whether a string is a UUID.
     *
     * @param string $value The candidate.
     * @return bool
     */
    public static function is_uuid(string $value): bool {
        return (bool) preg_match('/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i', $value);
    }

    /**
     * Validate a pasted registration invite URL.
     *
     * It must be an https URL (http only when the configured Engage base URL is http), have a
     * path of /lti/register/<token>/, carry no credentials, query or fragment, and match the
     * configured Engage origin when one is configured.
     *
     * @param string $url The pasted invite URL.
     * @return string|null A language string identifier describing the problem, or null when valid.
     */
    public static function validate_invite_url(string $url): ?string {
        $url = trim($url);
        $parts = parse_url($url);
        if ($parts === false || empty($parts['scheme']) || empty($parts['host'])) {
            return 'invalidinvite';
        }
        if (isset($parts['user']) || isset($parts['pass']) || isset($parts['query']) || isset($parts['fragment'])) {
            return 'invalidinvite';
        }
        $origin = strtolower($parts['scheme']) . '://' . strtolower($parts['host'])
            . (isset($parts['port']) ? ':' . (int) $parts['port'] : '');
        $configured = self::get_base_url();
        $httpallowed = $configured !== null && strpos($configured, 'http://') === 0;
        if (strtolower($parts['scheme']) !== 'https' && !$httpallowed) {
            return 'invalidinvite';
        }
        if (strtolower($parts['scheme']) !== 'https' && strtolower($parts['scheme']) !== 'http') {
            return 'invalidinvite';
        }
        $path = $parts['path'] ?? '';
        if (!preg_match('#^' . preg_quote(self::INVITE_PATH_PREFIX, '#') . '[A-Za-z0-9_-]{16,256}/?$#', $path)) {
            return 'invalidinvite';
        }
        if ($configured !== null && $configured !== $origin) {
            return 'invitehostmismatch';
        }
        return null;
    }
}
