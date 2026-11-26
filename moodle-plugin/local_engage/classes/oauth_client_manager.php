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
 * Creates, reads and updates the Engage OAuth client in the optional local_oauth2 plugin.
 *
 * Every method is idempotent. Secrets are returned to the caller and never logged or stored
 * anywhere except Moodle's local_oauth2_client table.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class oauth_client_manager {
    /** @var string OAuth client id registered in local_oauth2. */
    public const OAUTH_CLIENT_ID = 'engage';

    /** @var string OAuth scopes requested by Engage. */
    public const OAUTH_SCOPE = 'openid profile email';

    /**
     * Whether the optional local_oauth2 plugin is installed with the table layout this code writes to.
     *
     * @return bool
     */
    public static function is_available(): bool {
        global $DB;
        if (\core_component::get_component_directory('local_oauth2') === null) {
            return false;
        }
        if (!$DB->get_manager()->table_exists('local_oauth2_client')) {
            return false;
        }
        $columns = array_keys($DB->get_columns('local_oauth2_client'));
        return !array_diff(['client_id', 'client_secret', 'redirect_uri', 'scope', 'require_pkce'], $columns);
    }

    /**
     * Generate a random OAuth client secret.
     *
     * @return string
     */
    public static function generate_secret(): string {
        return random_string(48);
    }

    /**
     * Insert or update the Engage OAuth client in local_oauth2 with the given secret and redirect URI.
     *
     * local_oauth2 has no API for this (7.0 spike), so this writes its client table directly and
     * stores the secret the way the plugin itself does.
     *
     * @param string $secret The OAuth client secret.
     * @param string $redirecturi The Engage callback URL.
     * @return array{client_id: string, client_secret: string}|null Null when local_oauth2 is unavailable.
     */
    public static function save_client(string $secret, string $redirecturi): ?array {
        global $DB;
        if (!self::is_available()) {
            return null;
        }
        $existing = $DB->get_record('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID]);
        $record = (object) [
            'client_id' => self::OAUTH_CLIENT_ID,
            'client_secret' => $secret,
            'redirect_uri' => $redirecturi,
            'scope' => self::OAUTH_SCOPE,
            'require_pkce' => 1,
        ];
        if ($existing) {
            $record->id = $existing->id;
            $DB->update_record('local_oauth2_client', $record);
        } else {
            $DB->insert_record('local_oauth2_client', $record);
        }
        return ['client_id' => self::OAUTH_CLIENT_ID, 'client_secret' => $secret];
    }

    /**
     * Create or update the Engage OAuth client in local_oauth2 and rotate its secret.
     *
     * @param string $redirecturi The Engage callback URL.
     * @return array{client_id: string, client_secret: string}|null Null when local_oauth2 is unavailable.
     */
    public static function provision_client(string $redirecturi): ?array {
        return self::save_client(self::generate_secret(), $redirecturi);
    }

    /**
     * Read the Engage OAuth client from local_oauth2, if it exists.
     *
     * @return array{client_id: string, client_secret: string}|null
     */
    public static function read_client(): ?array {
        global $DB;
        if (!self::is_available()) {
            return null;
        }
        $client = $DB->get_record('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID]);
        if (!$client || (string) $client->client_secret === '') {
            return null;
        }
        return ['client_id' => (string) $client->client_id, 'client_secret' => (string) $client->client_secret];
    }

    /**
     * Point the existing Engage OAuth client at its final callback URL.
     *
     * @param string $redirecturi The Engage callback URL.
     * @return bool Whether a client was updated.
     */
    public static function update_redirect_uri(string $redirecturi): bool {
        global $DB;
        if (!self::is_available()) {
            return false;
        }
        $client = $DB->get_record('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID]);
        if (!$client) {
            return false;
        }
        $DB->set_field('local_oauth2_client', 'redirect_uri', $redirecturi, ['id' => $client->id]);
        return true;
    }

    /**
     * Delete the Engage OAuth client from local_oauth2, if it exists.
     *
     * @return bool Whether a client record was deleted.
     */
    public static function delete_client(): bool {
        global $DB;
        if (!self::is_available()) {
            return false;
        }
        if (!$DB->record_exists('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID])) {
            return false;
        }
        $DB->delete_records('local_oauth2_client', ['client_id' => self::OAUTH_CLIENT_ID]);
        return true;
    }

    /**
     * Build the Engage OAuth callback URL for a login provider.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @param string $providerid The Engage login provider UUID.
     * @return string
     */
    public static function redirect_uri(string $engageorigin, string $providerid): string {
        return $engageorigin . '/auth/callback/' . strtolower($providerid) . '/';
    }
}
