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

defined('MOODLE_INTERNAL') || die();

global $CFG;
require_once($CFG->libdir . '/filelib.php');

/**
 * Sends the credential push with Moodle's own curl class.
 *
 * Moodle's curl security helper stays on: the Engage address must pass the site's
 * curlsecurityblockedhosts and curlsecurityallowedport settings, like every other server-side
 * request. A development site that talks to a local Engage relaxes those settings itself.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class curl_transport implements http_transport {
    /** @var int Seconds allowed to connect. */
    public const CONNECT_TIMEOUT = 5;

    /** @var int Seconds allowed for the whole request. */
    public const TIMEOUT = 20;

    /**
     * POST a JSON document.
     *
     * @param string $url The absolute URL.
     * @param string $body The exact request body to send.
     * @param string[] $headers Header lines.
     * @return array{status: int, body: string, error: string}
     */
    public function post_json(string $url, string $body, array $headers): array {
        $curl = new \curl();
        $curl->setHeader($headers);
        $response = $curl->post($url, $body, [
            'CURLOPT_FOLLOWLOCATION' => 0,
            'CURLOPT_MAXREDIRS' => 0,
            'CURLOPT_CONNECTTIMEOUT' => self::CONNECT_TIMEOUT,
            'CURLOPT_TIMEOUT' => self::TIMEOUT,
        ]);
        $info = $curl->get_info();
        $status = (int) ($info['http_code'] ?? 0);
        $error = '';
        if ($curl->get_errno() || $status === 0) {
            // Includes requests refused by Moodle's curl security helper.
            $error = is_string($response) && $response !== '' ? $response : (string) $curl->error;
            if ($error === '') {
                $error = 'no response';
            }
            $response = '';
        }
        return ['status' => $status, 'body' => is_string($response) ? $response : '', 'error' => $error];
    }
}
