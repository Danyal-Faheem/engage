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
 * The one HTTP call the credential push needs, so that tests can replace it.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
interface http_transport {
    /**
     * POST a JSON document.
     *
     * Implementations must not follow redirects and must return the body of error responses.
     *
     * @param string $url The absolute URL.
     * @param string $body The exact request body to send.
     * @param string[] $headers Header lines, for example "Content-Type: application/json".
     * @return array{status: int, body: string, error: string} The HTTP status (0 when no response
     *     was received), the response body, and a transport error description (empty on success).
     */
    public function post_json(string $url, string $body, array $headers): array;
}
