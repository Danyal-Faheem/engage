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

use local_engage\tests\fixtures\fake_http_transport;

#[\PHPUnit\Framework\Attributes\CoversClass(pusher::class)]
#[\PHPUnit\Framework\Attributes\CoversClass(push_result::class)]
/**
 * Tests for the signed credential push.
 *
 * @package    local_engage
 * @category   test
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 * @covers     \local_engage\pusher
 * @covers     \local_engage\push_result
 */
final class pusher_test extends \advanced_testcase {
    /**
     * Load the fake HTTP transport.
     */
    public static function setUpBeforeClass(): void {
        parent::setUpBeforeClass();
        require_once(__DIR__ . '/fixtures/fake_http_transport.php');
    }

    /**
     * The body carries the base URL and token, and the OAuth client only when given.
     */
    public function test_build_body(): void {
        $plain = json_decode(pusher::build_body('https://moodle.example.edu', 'tok'), true);
        $this->assertSame(['base_url' => 'https://moodle.example.edu', 'ws_token' => 'tok'], $plain);
        $this->assertArrayNotHasKey('action', $plain);

        $withoauth = json_decode(pusher::build_body('https://m.example.edu', 'tok', [
            'client_id' => 'engage', 'client_secret' => 'sec',
        ]), true);
        $this->assertSame(['client_id' => 'engage', 'client_secret' => 'sec'], $withoauth['oauth']);
    }

    /**
     * The assertion verifies with the site's public LTI key and carries the contract claims.
     */
    public function test_sign_is_verifiable_with_the_platform_key(): void {
        global $CFG;
        $this->resetAfterTest();
        $body = pusher::build_body($CFG->wwwroot, 'tok');
        $jwt = pusher::sign($body, 'client-abc');
        [$header, $claims, $signingdata, $signature] = fake_http_transport::decode_assertion(['Authorization: Bearer ' . $jwt]);

        $platform = pusher::get_platform_key();
        $this->assertSame('RS256', $header['alg']);
        $this->assertSame($platform['kid'], $header['kid']);
        $details = openssl_pkey_get_details(openssl_pkey_get_private($platform['key']));
        $this->assertSame(1, openssl_verify($signingdata, $signature, $details['key'], OPENSSL_ALGO_SHA256));

        $this->assertSame($CFG->wwwroot, $claims['iss']);
        $this->assertSame('client-abc', $claims['aud']);
        $this->assertLessThanOrEqual(300, $claims['exp'] - $claims['iat']);
        $this->assertGreaterThan(0, $claims['exp'] - $claims['iat']);
        $this->assertGreaterThanOrEqual(16, strlen($claims['jti']));
        $this->assertSame(hash('sha256', $body), $claims['bsh']);
        // The JWKS Moodle publishes advertises the same kid.
        $this->assertSame($platform['kid'], \mod_lti\local\ltiopenid\jwks_helper::get_jwks()['keys'][0]['kid']);
    }

    /**
     * Two assertions never share a jti.
     */
    public function test_jti_is_unique(): void {
        $this->resetAfterTest();
        $a = fake_http_transport::decode_assertion(['Authorization: Bearer ' . pusher::sign('{}', 'c')]);
        $b = fake_http_transport::decode_assertion(['Authorization: Bearer ' . pusher::sign('{}', 'c')]);
        $this->assertNotSame($a[1]['jti'], $b[1]['jti']);
    }

    /**
     * The push goes to the endpoint, with a body-bound assertion, and the secrets only in the body.
     */
    public function test_push_sends_signed_request(): void {
        global $CFG;
        $this->resetAfterTest();
        $transport = new fake_http_transport([[
            'status' => 200,
            'body' => json_encode([
                'status' => 'connected', 'connector_id' => '7',
                'login_provider_id' => '123e4567-e89b-12d3-a456-426614174000',
            ]),
        ]]);
        $result = (new pusher($transport))->push('https://engage.example.edu', 'cid', 'tok', [
            'client_id' => 'engage', 'client_secret' => 'sec',
        ]);

        $this->assertTrue($result->is_success());
        $this->assertSame('7', $result->connectorid);
        $this->assertSame('123e4567-e89b-12d3-a456-426614174000', $result->loginproviderid);

        $request = $transport->requests[0];
        $this->assertSame('https://engage.example.edu/lti/platform/connect/', $request['url']);
        $this->assertContains('Content-Type: application/json', $request['headers']);
        [, $claims] = fake_http_transport::decode_assertion($request['headers']);
        $this->assertSame(hash('sha256', $request['body']), $claims['bsh']);
        $this->assertSame('cid', $claims['aud']);
        $body = json_decode($request['body'], true);
        $this->assertSame($CFG->wwwroot, $body['base_url']);
        $this->assertSame('tok', $body['ws_token']);
        $this->assertStringNotContainsString('tok', implode("\n", $request['headers']));
    }

    /**
     * Provides every error code with the status Engage documents.
     *
     * @return array
     */
    public static function error_code_provider(): array {
        $cases = [];
        foreach (push_result::ENGAGE_ERRORS as $code) {
            $cases[$code] = [$code];
        }
        return $cases;
    }

    /**
     * Each documented error code maps to its own result and to an existing language string.
     *
     * @param string $code The Engage error code.
     * @dataProvider error_code_provider
     */
    #[\PHPUnit\Framework\Attributes\DataProvider('error_code_provider')]
    public function test_error_codes_map_to_strings(string $code): void {
        $status = $code === 'pending_approval' ? 409 : 400;
        $result = pusher::interpret($status, json_encode(['error' => $code, 'detail' => 'Because.']));
        $this->assertFalse($result->is_success());
        $this->assertSame($code, $result->code);
        $this->assertSame($status, $result->status);
        $this->assertSame('Because.', $result->detail);
        $this->assertSame('push_' . $code, $result->get_string_identifier());
        $this->assertTrue(get_string_manager()->string_exists('push_' . $code, 'local_engage'));
    }

    /**
     * Pending approval is a waiting state, not a failure.
     */
    public function test_pending_approval_is_pending(): void {
        $result = pusher::interpret(409, json_encode(['error' => 'pending_approval', 'detail' => 'x']));
        $this->assertTrue($result->is_pending());
        $this->assertStringContainsString('Waiting for approval', get_string($result->get_string_identifier(), 'local_engage'));
    }

    /**
     * Transport failures and unexpected bodies map to their own codes.
     */
    public function test_transport_and_format_failures(): void {
        $down = pusher::interpret(0, '', 'refused');
        $this->assertSame('unreachable', $down->code);
        $this->assertSame('refused', $down->detail);

        $html = pusher::interpret(502, '<html>bad gateway</html>');
        $this->assertSame('bad_response', $html->code);

        $unknown = pusher::interpret(400, json_encode(['error' => 'something_new']));
        $this->assertSame('bad_response', $unknown->code);

        // A 200 that does not say "connected" is not a success.
        $this->assertFalse(pusher::interpret(200, json_encode(['status' => 'queued']))->is_success());

        // An invalid provider id is ignored rather than stored.
        $odd = pusher::interpret(200, json_encode(['status' => 'connected', 'connector_id' => 1, 'login_provider_id' => 'x']));
        $this->assertTrue($odd->is_success());
        $this->assertNull($odd->loginproviderid);

        $this->assertSame('push_unknown', (new push_result('invented'))->get_string_identifier());
    }

    /**
     * The disconnect notice is signed for the site's base URL and the 'disconnect' action only.
     * It needs a "disconnected" answer.
     */
    public function test_disconnect_sends_signed_base_url_only(): void {
        global $CFG;
        $this->resetAfterTest();
        $transport = new fake_http_transport([[
            'status' => 200,
            'body' => json_encode(['status' => 'disconnected']),
        ]]);

        $this->assertTrue((new pusher($transport))->disconnect('https://engage.example.edu', 'cid'));

        $request = $transport->requests[0];
        $this->assertSame('https://engage.example.edu/lti/platform/disconnect/', $request['url']);
        $this->assertSame(
            ['base_url' => $CFG->wwwroot, 'action' => 'disconnect'],
            json_decode($request['body'], true)
        );
        [, $claims] = fake_http_transport::decode_assertion($request['headers']);
        $this->assertSame('cid', $claims['aud']);
        $this->assertSame(hash('sha256', $request['body']), $claims['bsh']);
    }

    /**
     * Anything other than a 2xx "disconnected" answer is reported as not notified.
     */
    public function test_disconnect_reports_only_an_accepted_notice(): void {
        $this->resetAfterTest();
        $answers = [
            ['status' => 200, 'body' => json_encode(['status' => 'connected'])],
            ['status' => 401, 'body' => json_encode(['error' => 'replayed', 'detail' => 'used'])],
            ['status' => 0, 'body' => '', 'error' => 'timeout'],
        ];
        foreach ($answers as $answer) {
            $pusher = new pusher(new fake_http_transport([$answer]));
            $this->assertFalse($pusher->disconnect('https://engage.example.edu', 'cid'));
        }
    }
}
