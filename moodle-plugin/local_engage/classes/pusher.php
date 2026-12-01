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

use mod_lti\local\ltiopenid\jwks_helper;

/**
 * Sends the connector credentials to Engage, authenticated by Moodle's LTI platform key.
 *
 * The request carries a short-lived RS256 JWT signed with the private key behind Moodle's own LTI
 * JWKS (mod_lti/privatekey and mod_lti/kid, via jwks_helper::get_private_key()). Engage verifies
 * it against the JWKS URL it learned during Dynamic Registration. The "bsh" claim binds the token
 * to the exact request body. Secrets are only ever in the request body and are never logged.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class pusher {
    /** @var string Path of the push endpoint on the Engage origin. */
    public const ENDPOINT_PATH = '/lti/platform/connect/';

    /** @var string Path of the disconnect endpoint on the Engage origin. */
    public const DISCONNECT_PATH = '/lti/platform/disconnect/';

    /** @var string Path of the nudge endpoint on the Engage origin. */
    public const NUDGE_PATH = '/lti/platform/nudge/';

    /** @var string[] The membership changes a nudge may name. */
    public const NUDGE_REASONS = ['enrolment', 'group', 'cohort'];

    /** @var int Lifetime of the signed assertion in seconds (Engage accepts at most 300). */
    public const ASSERTION_LIFETIME = 120;

    /** @var http_transport The HTTP layer. */
    private http_transport $transport;

    /**
     * Create a pusher.
     *
     * @param http_transport|null $transport The HTTP layer; Moodle's curl by default.
     */
    public function __construct(?http_transport $transport = null) {
        $this->transport = $transport ?? new curl_transport();
    }

    /**
     * Build the JSON request body.
     *
     * @param string $baseurl The Moodle site URL.
     * @param string $token The connector web service token.
     * @param array|null $oauth The OAuth client (client_id and client_secret), if any.
     * @return string The JSON document. It is hashed and sent exactly as returned.
     */
    public static function build_body(string $baseurl, string $token, ?array $oauth = null): string {
        $payload = ['base_url' => $baseurl, 'ws_token' => $token];
        if ($oauth !== null) {
            $payload['oauth'] = [
                'client_id' => (string) $oauth['client_id'],
                'client_secret' => (string) $oauth['client_secret'],
            ];
        }
        return json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    }

    /**
     * Sign an assertion for a request body with the site's LTI platform key.
     *
     * @param string $body The exact request body.
     * @param string $clientid The client id of the Engage tool registration (the audience).
     * @param string $key PEM private key; defaults to the LTI platform key.
     * @param string $kid Key id; defaults to the LTI platform kid.
     * @return string The compact JWS.
     * @throws \moodle_exception When the site has no usable platform key.
     */
    public static function sign(string $body, string $clientid, string $key = '', string $kid = ''): string {
        global $CFG;
        if ($key === '' || $kid === '') {
            $platform = self::get_platform_key();
            $key = $platform['key'];
            $kid = $platform['kid'];
        }
        $now = time();
        $header = ['typ' => 'JWT', 'alg' => 'RS256', 'kid' => $kid];
        $claims = [
            'iss' => $CFG->wwwroot,
            'aud' => $clientid,
            'iat' => $now,
            'exp' => $now + self::ASSERTION_LIFETIME,
            'jti' => bin2hex(random_bytes(16)),
            'bsh' => hash('sha256', $body),
        ];
        $signingdata = self::base64url(json_encode($header)) . '.' . self::base64url(json_encode($claims));
        $privatekey = openssl_pkey_get_private($key);
        $signature = '';
        if ($privatekey === false || !openssl_sign($signingdata, $signature, $privatekey, OPENSSL_ALGO_SHA256)) {
            throw new \moodle_exception('push_not_ready', 'local_engage');
        }
        return $signingdata . '.' . self::base64url($signature);
    }

    /**
     * The LTI platform private key and its key id, as Moodle publishes them in its JWKS.
     *
     * @return array{key: string, kid: string}
     * @throws \moodle_exception When the site has no key.
     */
    public static function get_platform_key(): array {
        global $CFG;
        require_once($CFG->dirroot . '/mod/lti/upgradelib.php');
        // Creates the key on first use, as Moodle does when the LTI module is installed.
        mod_lti_verify_private_key();
        $platform = jwks_helper::get_private_key();
        if (empty($platform['key']) || empty($platform['kid'])) {
            throw new \moodle_exception('push_not_ready', 'local_engage');
        }
        return ['key' => (string) $platform['key'], 'kid' => (string) $platform['kid']];
    }

    /**
     * Send the credentials to Engage.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param string $clientid The client id of the Engage tool registration in Moodle.
     * @param string $token The connector web service token.
     * @param array|null $oauth The OAuth client (client_id and client_secret), if any.
     * @return push_result The outcome. It never contains a secret.
     */
    public function push(string $engageorigin, string $clientid, string $token, ?array $oauth = null): push_result {
        global $CFG;
        $body = self::build_body($CFG->wwwroot, $token, $oauth);
        try {
            $assertion = self::sign($body, $clientid);
        } catch (\moodle_exception $exception) {
            return new push_result(push_result::NOT_READY, 0, 'LTI platform key unavailable');
        }
        $response = $this->transport->post_json($engageorigin . self::ENDPOINT_PATH, $body, [
            'Authorization: Bearer ' . $assertion,
            'Content-Type: application/json',
            'Accept: application/json',
        ]);
        return self::interpret($response['status'], $response['body'], $response['error']);
    }

    /**
     * Tell Engage that this site disconnected, so it turns off the sign-in and connector it paired.
     *
     * The request carries no secret: the signed body holds only the base URL and the action
     * 'disconnect'. Engage refuses a disconnect without that action, and refuses a connect body
     * that carries it. The caller disconnects locally whatever the answer, so this only reports
     * whether Engage accepted the notice.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param string $clientid The client id of the Engage tool registration in Moodle.
     * @return bool True only when Engage answered 2xx with status "disconnected".
     */
    public function disconnect(string $engageorigin, string $clientid): bool {
        global $CFG;
        $body = json_encode(['base_url' => $CFG->wwwroot, 'action' => 'disconnect'], JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
        $response = $this->post_signed($engageorigin . self::DISCONNECT_PATH, $body, $clientid);
        return $response !== null && self::accepted($response, 'disconnected');
    }

    /**
     * Sign a JSON body with the site's LTI platform key and post it to an Engage endpoint.
     *
     * @param string $url The full Engage URL.
     * @param string $body The exact JSON body; it is signed and sent as given.
     * @param string $clientid The client id of the Engage tool registration (the audience).
     * @return array|null The transport response, or null when the site has no usable platform key.
     */
    private function post_signed(string $url, string $body, string $clientid): ?array {
        try {
            $assertion = self::sign($body, $clientid);
        } catch (\moodle_exception $exception) {
            return null;
        }
        return $this->transport->post_json($url, $body, [
            'Authorization: Bearer ' . $assertion,
            'Content-Type: application/json',
            'Accept: application/json',
        ]);
    }

    /**
     * Whether Engage answered 2xx with the expected status word.
     *
     * @param array $response The transport response.
     * @param string $status The status word Engage must return, such as "disconnected".
     * @return bool
     */
    private static function accepted(array $response, string $status): bool {
        $data = json_decode($response['body'], true);
        return $response['status'] >= 200 && $response['status'] < 300
            && is_array($data) && ($data['status'] ?? null) === $status;
    }

    /**
     * Tell Engage that enrolments, groups or cohorts changed, so it queues a sync soon.
     *
     * The signed body holds the base URL, the action 'nudge', the reason and, for enrolment and
     * group changes, the Moodle course id. It holds no user data. A nudge is best effort: Engage
     * coalesces repeats and its scheduled sync covers anything missed, so a refusal is only logged.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param string $clientid The client id of the Engage tool registration in Moodle.
     * @param string $reason One of NUDGE_REASONS.
     * @param string|null $courseid The Moodle course id, or null for a cohort change.
     * @return bool True only when Engage answered 2xx with status "nudged".
     */
    public function nudge(string $engageorigin, string $clientid, string $reason, ?string $courseid = null): bool {
        global $CFG;
        $payload = ['base_url' => $CFG->wwwroot, 'action' => 'nudge', 'reason' => $reason];
        if ($courseid !== null) {
            $payload['course_id'] = $courseid;
        }
        $body = json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
        $response = $this->post_signed($engageorigin . self::NUDGE_PATH, $body, $clientid);
        return $response !== null && self::accepted($response, 'nudged');
    }

    /**
     * Turn an HTTP response into a result.
     *
     * @param int $status The HTTP status, 0 when there was none.
     * @param string $body The response body.
     * @param string $error The transport error, if any.
     * @return push_result
     */
    public static function interpret(int $status, string $body, string $error = ''): push_result {
        if ($status === 0) {
            return new push_result(push_result::UNREACHABLE, 0, $error);
        }
        $data = json_decode($body, true);
        if (!is_array($data)) {
            return new push_result(push_result::BAD_RESPONSE, $status, 'HTTP ' . $status);
        }
        if ($status >= 200 && $status < 300 && ($data['status'] ?? null) === push_result::CONNECTED) {
            return self::connected_result($status, $data);
        }
        return self::error_result($status, $data);
    }

    /**
     * Build a connected push result from a decoded 2xx response payload.
     *
     * @param int $status The HTTP status code.
     * @param array $data The decoded JSON response body.
     * @return push_result
     */
    private static function connected_result(int $status, array $data): push_result {
        $provider = $data['login_provider_id'] ?? null;
        return new push_result(
            push_result::CONNECTED,
            $status,
            '',
            isset($data['connector_id']) ? (string) $data['connector_id'] : null,
            is_string($provider) && engage_config::is_uuid($provider) ? strtolower($provider) : null
        );
    }

    /**
     * Build an error or bad-response push result from a decoded response payload.
     *
     * @param int $status The HTTP status code.
     * @param array $data The decoded JSON response body.
     * @return push_result
     */
    private static function error_result(int $status, array $data): push_result {
        $code = isset($data['error']) && is_string($data['error']) ? $data['error'] : '';
        $detail = isset($data['detail']) && is_string($data['detail']) ? \core_text::substr($data['detail'], 0, 255) : '';
        if ($code === '' || !in_array($code, push_result::ENGAGE_ERRORS, true)) {
            return new push_result(push_result::BAD_RESPONSE, $status, 'HTTP ' . $status);
        }
        return new push_result($code, $status, $detail);
    }

    /**
     * Base64url encode without padding.
     *
     * @param string $data The raw bytes.
     * @return string
     */
    private static function base64url(string $data): string {
        return rtrim(strtr(base64_encode($data), '+/', '-_'), '=');
    }
}
