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
 * The logic behind the "Connect to Engage" admin page.
 *
 * The wizard state is kept in plugin config (wizardstate, lasterror, lasterrordetail, lastpush).
 * The connector web service token and the OAuth client secret are never kept there: the token
 * lives in Moodle's external_tokens table and the secret in local_oauth2's client table, and both
 * are read from there for each push.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class connect_wizard {
    /** @var string No Engage address is known and no registration exists. */
    public const STATE_NOT_CONFIGURED = 'notconfigured';

    /** @var string The invite was handed to Moodle's registration; the tool is not there yet. */
    public const STATE_REGISTRATION_STARTED = 'registrationstarted';

    /** @var string Credentials are ready but Engage staff have not approved the registration. */
    public const STATE_WAITING_APPROVAL = 'waitingapproval';

    /** @var string The tool is registered; "Finish setup" is the next step. */
    public const STATE_READY = 'ready';

    /** @var string Engage accepted the credentials. */
    public const STATE_CONNECTED = 'connected';

    /** @var string The last push failed for a reason other than approval. */
    public const STATE_ERROR = 'error';

    /** @var string Redirect URI placeholder until Engage reports the login provider id. */
    public const PENDING_CALLBACK_PATH = '/auth/callback/pending/';

    /** @var pusher The credential pusher. */
    private pusher $pusher;

    /** @var \core\lock\lock_factory|null Optional lock factory override (defaults lazily to core lock config). */
    private ?\core\lock\lock_factory $lockfactory;

    /** @var bool Whether the last disconnect reached Engage, see disconnect_notified_engage(). */
    private bool $notifiedengage = false;

    /**
     * Create the wizard.
     *
     * @param pusher|null $pusher The pusher; the default one uses Moodle's curl.
     * @param \core\lock\lock_factory|null $lockfactory Optional lock factory override for tests.
     */
    public function __construct(?pusher $pusher = null, ?\core\lock\lock_factory $lockfactory = null) {
        $this->pusher = $pusher ?? new pusher();
        $this->lockfactory = $lockfactory;
    }

    /**
     * The URL that starts Moodle's own LTI Advantage Dynamic Registration for an invite.
     *
     * @param string $invite A validated invite URL.
     * @return \moodle_url
     */
    public static function registration_start_url(string $invite): \moodle_url {
        return new \moodle_url('/mod/lti/startltiadvregistration.php', [
            'url' => trim($invite),
            'sesskey' => sesskey(),
        ]);
    }

    /**
     * The current wizard state.
     *
     * @return string One of the STATE_* constants.
     */
    public function get_state(): string {
        $stored = (string) get_config('local_engage', 'wizardstate');
        if (in_array($stored, [self::STATE_CONNECTED, self::STATE_WAITING_APPROVAL, self::STATE_ERROR], true)) {
            return $stored;
        }
        $origin = engage_config::get_base_url();
        if ($origin !== null && lti_tool_manager::find_type($origin) !== null) {
            return self::STATE_READY;
        }
        return $stored === self::STATE_REGISTRATION_STARTED ? self::STATE_REGISTRATION_STARTED : self::STATE_NOT_CONFIGURED;
    }

    /**
     * Whether setup finished and the site is paired with Engage, read from stored config only.
     *
     * Cheap enough for event observers, which run on every membership change.
     *
     * @return bool
     */
    public static function is_connected(): bool {
        return (string) get_config('local_engage', 'wizardstate') === self::STATE_CONNECTED;
    }

    /**
     * The last push error, for display.
     *
     * @return array{code: string, detail: string}|null Null when the last push did not fail.
     */
    public function get_last_error(): ?array {
        $code = (string) get_config('local_engage', 'lasterror');
        if ($code === '') {
            return null;
        }
        return ['code' => $code, 'detail' => (string) get_config('local_engage', 'lasterrordetail')];
    }

    /**
     * Validate an invite and remember the Engage origin; the caller then loads the start URL.
     *
     * @param string $invite The pasted invite URL.
     * @return string|null A language string identifier describing the problem, or null on success.
     */
    public function start_registration(string $invite): ?string {
        $this->require_admin();
        $error = engage_config::validate_invite_url($invite);
        if ($error !== null) {
            return $error;
        }
        $parts = parse_url(trim($invite));
        $origin = engage_config::normalise_origin(
            $parts['scheme'] . '://' . $parts['host'] . (isset($parts['port']) ? ':' . $parts['port'] : '')
        );
        if (engage_config::get_base_url() === null) {
            set_config('baseurl', (string) $origin, 'local_engage');
        }
        set_config('wizardstate', self::STATE_REGISTRATION_STARTED, 'local_engage');
        return null;
    }

    /**
     * Finish setup: activate the tool, provision the connector, and push the credentials.
     *
     * @param string $iprestriction Optional comma-separated IP/CIDR list for the token.
     * @return push_result The outcome of the push (or why it could not start).
     * @throws \invalid_parameter_exception When the IP restriction is malformed.
     */
    public function finish_setup(string $iprestriction = ''): push_result {
        $this->require_admin();
        if (!provisioner::is_valid_ip_restriction($iprestriction)) {
            throw new \invalid_parameter_exception('ip restriction');
        }
        return $this->with_wizard_lock(function () use ($iprestriction): push_result {
            $origin = engage_config::get_base_url();
            if ($origin !== null) {
                lti_tool_manager::activate_and_configure_types($origin);
            }
            return $this->provision_and_push($origin, $iprestriction);
        }, new push_result(push_result::BUSY, 0, 'another setup operation is in progress'));
    }

    /**
     * Rotate the web service token (and OAuth secret) and push the new values.
     *
     * @param string $iprestriction Optional comma-separated IP/CIDR list for the token.
     * @return push_result The outcome of the push.
     * @throws \invalid_parameter_exception When the IP restriction is malformed.
     */
    public function rotate(string $iprestriction = ''): push_result {
        $this->require_admin();
        if (!provisioner::is_valid_ip_restriction($iprestriction)) {
            throw new \invalid_parameter_exception('ip restriction');
        }
        return $this->with_wizard_lock(function () use ($iprestriction): push_result {
            return $this->provision_and_push(engage_config::get_base_url(), $iprestriction);
        }, new push_result(push_result::BUSY, 0, 'another setup operation is in progress'));
    }

    /**
     * Push the credentials Moodle already holds again, without rotating them.
     *
     * Used by the "Check again" button and the scheduled task, which runs without a user.
     *
     * @return push_result The outcome of the push.
     */
    public function retry_push(): push_result {
        return $this->with_wizard_lock(function (): push_result {
            $origin = engage_config::get_base_url();
            $type = $origin !== null ? lti_tool_manager::find_type($origin) : null;
            $token = provisioner::get_token();
            if ($type === null || $token === null) {
                return $this->record(new push_result(push_result::NOT_READY, 0, 'no tool or no token'));
            }
            $oauth = oauth_client_manager::read_client();
            $result = $this->pusher->push((string) $origin, (string) $type->clientid, $token, $oauth);
            if ($result->is_success()) {
                $setup = provisioner::ensure_connector_setup();
                provisioner::revoke_other_tokens($setup['service'], $setup['userid'], $token);
                if ($result->loginproviderid !== null) {
                    set_config('loginproviderid', $result->loginproviderid, 'local_engage');
                    oauth_client_manager::update_redirect_uri(
                        oauth_client_manager::redirect_uri((string) $origin, $result->loginproviderid)
                    );
                }
            }
            return $this->record($result);
        }, new push_result(push_result::BUSY, 0, 'another setup operation is in progress'));
    }

    /**
     * Tell Engage, revoke the connector token and forget the connection.
     *
     * Engage is told first, on a best-effort basis. When it accepts, it turns off this site's
     * sign-in provider and connector, and it keeps its registration. A failed notice never stops
     * the local disconnect; disconnect_notified_engage() reports which case happened.
     *
     * @return int The number of tokens revoked.
     * @throws \moodle_exception When another wizard operation holds the lock.
     */
    public function disconnect(): int {
        $this->require_admin();
        $this->notifiedengage = false;
        return $this->with_wizard_lock(function (): int {
            $this->notifiedengage = $this->notify_engage_disconnect();
            $count = provisioner::revoke_token();
            oauth_client_manager::delete_client();
            set_config('loginproviderid', '', 'local_engage');
            set_config('wizardstate', '', 'local_engage');
            set_config('lasterror', '', 'local_engage');
            set_config('lasterrordetail', '', 'local_engage');
            return $count;
        });
    }

    /**
     * Whether the last disconnect told Engage, which then turned off this site's sign-in and connector.
     *
     * @return bool
     */
    public function disconnect_notified_engage(): bool {
        return $this->notifiedengage;
    }

    /**
     * Tell Engage about a disconnect. Any failure is reported as "not notified", never thrown.
     *
     * @return bool True only when Engage accepted the notice.
     */
    private function notify_engage_disconnect(): bool {
        try {
            $origin = engage_config::get_base_url();
            $type = $origin !== null ? lti_tool_manager::find_type($origin) : null;
            return $type !== null && $this->pusher->disconnect((string) $origin, (string) $type->clientid);
        } catch (\Throwable $exception) {
            debugging('Could not tell Engage about the disconnect: ' . $exception->getMessage(), DEBUG_DEVELOPER);
            return false;
        }
    }

    /**
     * Run a wizard mutation under the connect_wizard lock.
     *
     * @param callable $callback The locked operation.
     * @param push_result|null $busyresult Returned without side effects on contention, or null to throw.
     * @return mixed
     * @throws \moodle_exception When the lock cannot be acquired and no busy result was supplied.
     */
    private function with_wizard_lock(callable $callback, ?push_result $busyresult = null): mixed {
        $factory = $this->lockfactory ?? \core\lock\lock_config::get_lock_factory('local_engage');
        $lock = $factory->get_lock('connect_wizard', 10);
        if (!$lock) {
            if ($busyresult !== null) {
                return $busyresult;
            }
            throw new \moodle_exception('result_busy', 'local_engage');
        }
        try {
            return $callback();
        } finally {
            $lock->release();
        }
    }

    /**
     * Require the capability that every wizard action needs.
     *
     * @throws \required_capability_exception
     */
    private function require_admin(): void {
        require_capability('moodle/site:config', \context_system::instance());
    }

    /**
     * Prepare new connector credentials, push them to Engage, and promote or discard them based on the result.
     *
     * @param string|null $origin The Engage origin.
     * @param string $iprestriction The IP restriction for the token.
     * @return push_result
     */
    private function provision_and_push(?string $origin, string $iprestriction): push_result {
        $type = $origin !== null ? lti_tool_manager::find_type($origin) : null;
        if ($type === null) {
            return $this->record(new push_result(push_result::NOT_READY, 0, 'no registered Engage tool'));
        }
        $previoustoken = provisioner::get_token();
        $existingoauth = oauth_client_manager::read_client();
        try {
            $setup = provisioner::ensure_connector_setup();
            $newtoken = provisioner::create_token($setup['service'], $setup['userid'], $iprestriction);
        } catch (\moodle_exception $exception) {
            return $this->record(new push_result(push_result::PROVISION_FAILED, 0, $exception->getMessage()));
        }

        $oauthpayload = null;
        $redirecturi = '';
        if (oauth_client_manager::is_available()) {
            $redirecturi = oauth_client_manager::redirect_uri(
                (string) $origin,
                engage_config::get_provider_id() ?? 'pending'
            );
            $oauthpayload = [
                'client_id' => oauth_client_manager::OAUTH_CLIENT_ID,
                'client_secret' => oauth_client_manager::generate_secret(),
            ];
        }

        $result = $this->pusher->push((string) $origin, (string) $type->clientid, $newtoken, $oauthpayload);
        if ($result->is_success()) {
            $this->promote_pushed_credentials($result, $setup, (string) $origin, $newtoken, $oauthpayload);
        } else {
            $this->handle_failed_push($result, $previoustoken, $oauthpayload, $existingoauth, $newtoken, $redirecturi);
        }
        return $this->record($result);
    }

    /**
     * Preserve ambiguous timeout credentials or revoke definitively rejected rotated credentials.
     *
     * @param push_result $result The failed push outcome.
     * @param string|null $previoustoken An existing token held before this push, if any.
     * @param array|null $oauthpayload The newly generated OAuth credentials, if available.
     * @param array|null $existingoauth The previously stored OAuth credentials, if any.
     * @param string $newtoken The newly minted web service token.
     * @param string $redirecturi The computed OAuth redirect URI.
     */
    private function handle_failed_push(
        push_result $result,
        ?string $previoustoken,
        ?array $oauthpayload,
        ?array $existingoauth,
        string $newtoken,
        string $redirecturi
    ): void {
        if ($result->code !== push_result::UNREACHABLE && $previoustoken !== null) {
            provisioner::revoke_token_value($newtoken);
            return;
        }
        if ($oauthpayload !== null && $existingoauth === null) {
            oauth_client_manager::save_client($oauthpayload['client_secret'], $redirecturi);
        }
    }

    /**
     * Promote newly pushed credentials by revoking older tokens and saving the OAuth client config.
     *
     * @param push_result $result The successful push outcome.
     * @param array $setup The connector setup containing service and userid.
     * @param string $origin The Engage origin.
     * @param string $newtoken The newly accepted web service token.
     * @param array|null $oauthpayload The generated OAuth client credentials, if available.
     */
    private function promote_pushed_credentials(
        push_result $result,
        array $setup,
        string $origin,
        string $newtoken,
        ?array $oauthpayload
    ): void {
        provisioner::revoke_other_tokens($setup['service'], $setup['userid'], $newtoken);
        if ($result->loginproviderid !== null) {
            set_config('loginproviderid', $result->loginproviderid, 'local_engage');
        }
        if ($oauthpayload !== null) {
            $providerid = $result->loginproviderid ?? engage_config::get_provider_id() ?? 'pending';
            oauth_client_manager::save_client(
                $oauthpayload['client_secret'],
                oauth_client_manager::redirect_uri($origin, $providerid)
            );
        }
    }

    /**
     * Store a push result as the wizard state.
     *
     * @param push_result $result The result.
     * @return push_result The same result.
     */
    private function record(push_result $result): push_result {
        if ($result->is_success()) {
            set_config('wizardstate', self::STATE_CONNECTED, 'local_engage');
            set_config('lasterror', '', 'local_engage');
            set_config('lasterrordetail', '', 'local_engage');
            set_config('lastpush', time(), 'local_engage');
        } else if ($result->is_pending()) {
            set_config('wizardstate', self::STATE_WAITING_APPROVAL, 'local_engage');
            set_config('lasterror', '', 'local_engage');
            set_config('lasterrordetail', '', 'local_engage');
        } else {
            set_config('wizardstate', self::STATE_ERROR, 'local_engage');
            set_config('lasterror', $result->code, 'local_engage');
            set_config('lasterrordetail', $result->detail, 'local_engage');
        }
        return $result;
    }
}
