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
        $parts = self::parse_http_origin($url);
        if ($parts === null || self::has_forbidden_url_parts($parts) || !self::is_root_path($parts)) {
            return null;
        }
        return self::format_origin($parts);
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
        $parts = self::parse_http_origin($url);
        if ($parts === null || self::has_forbidden_url_parts($parts)) {
            return 'invalidinvite';
        }
        $configured = self::get_base_url();
        if (!self::is_allowed_invite_scheme($parts['scheme'], $configured)) {
            return 'invalidinvite';
        }
        if (!self::is_valid_invite_path($parts['path'] ?? '')) {
            return 'invalidinvite';
        }
        if ($configured !== null && $configured !== self::format_origin($parts)) {
            return 'invitehostmismatch';
        }
        return null;
    }

    /**
     * Parse a candidate URL and ensure it has an http or https scheme and a host.
     *
     * @param string $url The candidate URL.
     * @return array|null The parsed URL components, or null if invalid or non-HTTP(S).
     */
    private static function parse_http_origin(string $url): ?array {
        $parts = parse_url(trim($url));
        if (!is_array($parts) || empty($parts['scheme']) || empty($parts['host'])) {
            return null;
        }
        $scheme = strtolower($parts['scheme']);
        if ($scheme !== 'http' && $scheme !== 'https') {
            return null;
        }
        return $parts;
    }

    /**
     * Whether a parsed URL carries credentials, a query string, or a fragment.
     *
     * @param array $parts Parsed URL components from parse_url().
     * @return bool
     */
    private static function has_forbidden_url_parts(array $parts): bool {
        foreach (['user', 'pass', 'query', 'fragment'] as $key) {
            if (isset($parts[$key])) {
                return true;
            }
        }
        return false;
    }

    /**
     * Whether a parsed URL has no path beyond the root slash.
     *
     * @param array $parts Parsed URL components from parse_url().
     * @return bool
     */
    private static function is_root_path(array $parts): bool {
        $path = $parts['path'] ?? '';
        return $path === '' || $path === '/';
    }

    /**
     * Format a parsed URL's scheme, lower-cased host, and optional port as an origin string.
     *
     * @param array $parts Parsed URL components with non-empty scheme and host.
     * @return string
     */
    private static function format_origin(array $parts): string {
        $origin = strtolower($parts['scheme']) . '://' . strtolower($parts['host']);
        if (isset($parts['port'])) {
            $origin .= ':' . (int) $parts['port'];
        }
        return $origin;
    }

    /**
     * Whether an invite URL scheme is allowed given the currently configured base URL.
     *
     * @param string $scheme The URL scheme.
     * @param string|null $configured The normalised configured Engage origin, if any.
     * @return bool
     */
    private static function is_allowed_invite_scheme(string $scheme, ?string $configured): bool {
        $lower = strtolower($scheme);
        if ($lower === 'https') {
            return true;
        }
        return $lower === 'http' && $configured !== null && strpos($configured, 'http://') === 0;
    }

    /**
     * Whether a URL path matches Engage's Dynamic Registration invite route.
     *
     * @param string $path The URL path component.
     * @return bool
     */
    private static function is_valid_invite_path(string $path): bool {
        return (bool) preg_match(
            '#^' . preg_quote(self::INVITE_PATH_PREFIX, '#') . '[A-Za-z0-9_-]{16,256}/?$#',
            $path
        );
    }
}
