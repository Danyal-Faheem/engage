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
 * The outcome of one credential push to Engage. Holds no secrets.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class push_result {
    /** @var string Code of a successful push. */
    public const CONNECTED = 'connected';

    /** @var string Code when Engage has not approved the registration yet (or it is disabled). */
    public const PENDING_APPROVAL = 'pending_approval';

    /** @var string Code when no HTTP response was received. */
    public const UNREACHABLE = 'unreachable';

    /** @var string Code when the response was not the expected JSON. */
    public const BAD_RESPONSE = 'bad_response';

    /** @var string Code when Moodle could not prepare the push (no key, no token, no tool). */
    public const NOT_READY = 'not_ready';

    /** @var string Code when provisioning the connector account failed before any push. */
    public const PROVISION_FAILED = 'provision_failed';

    /** @var string Code when another wizard operation already holds the lock. */
    public const BUSY = 'busy';

    /** @var string[] Error codes Engage documents for the push endpoint. */
    public const ENGAGE_ERRORS = [
        'invalid_json', 'too_large', 'missing_assertion', 'invalid_assertion', 'unknown_registration',
        'bad_signature', 'expired', 'replayed', 'not_dynamic', 'pending_approval', 'base_url_mismatch',
        'invalid_payload', 'secrets_key_missing', 'secrets_key_invalid', 'rate_limited', 'connector_conflict', 'jwks_unavailable',
    ];

    /**
     * Create a result.
     *
     * @param string $code The result code: "connected" or an error code.
     * @param int $status The HTTP status (0 when there was no response).
     * @param string $detail The detail text (Engage's, or a local description). Never a secret.
     * @param string|null $connectorid The Engage connector id on success.
     * @param string|null $loginproviderid The Engage login provider id on success, when one exists.
     */
    public function __construct(
        /** @var string The result code. */
        public readonly string $code,
        /** @var int The HTTP status. */
        public readonly int $status = 0,
        /** @var string The detail text. */
        public readonly string $detail = '',
        /** @var string|null The connector id. */
        public readonly ?string $connectorid = null,
        /** @var string|null The login provider id. */
        public readonly ?string $loginproviderid = null,
    ) {
    }

    /**
     * Whether the push succeeded.
     *
     * @return bool
     */
    public function is_success(): bool {
        return $this->code === self::CONNECTED;
    }

    /**
     * Whether the push should simply be retried later (Engage has not approved yet).
     *
     * @return bool
     */
    public function is_pending(): bool {
        return $this->code === self::PENDING_APPROVAL;
    }

    /**
     * The language string identifier that describes this result to an administrator.
     *
     * @return string An identifier in the local_engage component.
     */
    public function get_string_identifier(): string {
        if ($this->code === self::BUSY) {
            return 'result_busy';
        }
        $own = [self::CONNECTED, self::UNREACHABLE, self::BAD_RESPONSE, self::NOT_READY,
            self::PROVISION_FAILED];
        if (in_array($this->code, $own, true) || in_array($this->code, self::ENGAGE_ERRORS, true)) {
            return 'push_' . $this->code;
        }
        return 'push_unknown';
    }
}
