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

namespace local_engage\tests\fixtures;

use local_engage\http_transport;

/**
 * A transport that records requests and answers from a queue (the last answer repeats).
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class fake_http_transport implements http_transport {
    /** @var array The requests received: url, body and headers. */
    public array $requests = [];

    /** @var array The queued responses. */
    private array $responses;

    /**
     * Create the fake.
     *
     * @param array $responses Each: ['status' => int, 'body' => string, 'error' => string].
     */
    public function __construct(array $responses) {
        $this->responses = $responses;
    }

    /**
     * Record the request and answer.
     *
     * @param string $url The URL.
     * @param string $body The body.
     * @param string[] $headers The headers.
     * @return array The response.
     */
    public function post_json(string $url, string $body, array $headers): array {
        $this->requests[] = ['url' => $url, 'body' => $body, 'headers' => $headers];
        $response = count($this->responses) > 1 ? array_shift($this->responses) : $this->responses[0];
        return $response + ['status' => 0, 'body' => '', 'error' => ''];
    }

    /**
     * Split the bearer assertion of a request into its decoded parts.
     *
     * @param array $headers The header lines that were sent.
     * @return array{0: array, 1: array, 2: string, 3: string} Header, claims, signing input, signature.
     */
    public static function decode_assertion(array $headers): array {
        $bearer = '';
        foreach ($headers as $line) {
            if (strpos($line, 'Authorization: Bearer ') === 0) {
                $bearer = substr($line, strlen('Authorization: Bearer '));
            }
        }
        [$h, $c, $s] = explode('.', $bearer);
        $decode = static fn(string $part): string => base64_decode(strtr($part, '-_', '+/'));
        return [json_decode($decode($h), true), json_decode($decode($c), true), $h . '.' . $c, $decode($s)];
    }
}
