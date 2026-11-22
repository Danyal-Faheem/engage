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
 * Finds and configures dynamically registered Engage LTI 1.3 tool types.
 *
 * Moodle's Dynamic Registration always creates the tool with an embedded launch container and
 * pre-configured course visibility. This helper updates the launch container to a new window and
 * makes the tool visible in the activity chooser, optionally activating pending tools.
 *
 * @package    local_engage
 * @copyright  2026 Engage contributors
 * @license    http://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
class lti_tool_manager {
    /**
     * Find the LTI 1.3 tool types that were registered from an Engage origin, newest first.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @return \stdClass[] The lti_types records, keyed by id.
     */
    public static function find_types(string $engageorigin): array {
        global $CFG, $DB;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $found = [];
        $types = $DB->get_records(
            'lti_types',
            ['course' => get_site()->id, 'ltiversion' => LTI_VERSION_1P3],
            'id DESC'
        );
        foreach ($types as $type) {
            if (engage_config::normalise_origin(self::origin_of((string) $type->baseurl)) === $engageorigin) {
                $found[$type->id] = $type;
            }
        }
        return $found;
    }

    /**
     * The tool type that identifies this site to Engage: the newest one that was not rejected.
     *
     * Its client id is the "aud" of the signed credential push.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @return \stdClass|null The lti_types record, or null when none is registered.
     */
    public static function find_type(string $engageorigin): ?\stdClass {
        global $CFG;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        foreach (self::find_types($engageorigin) as $type) {
            if ((int) $type->state !== LTI_TOOL_STATE_REJECTED && !empty($type->clientid)) {
                return $type;
            }
        }
        return null;
    }

    /**
     * Configure dynamically registered Engage LTI tools without activating pending ones.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @return int[] Ids of the LTI tool types that were matched.
     */
    public static function configure_types(string $engageorigin): array {
        global $CFG;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $matched = [];
        foreach (self::find_types($engageorigin) as $type) {
            $matched[] = (int) $type->id;
            self::configure_type($type);
        }
        return $matched;
    }

    /**
     * Configure dynamically registered Engage LTI tools and activate any pending ones.
     *
     * @param string $engageorigin The normalised Engage origin.
     * @return int[] Ids of the LTI tool types that were matched.
     */
    public static function activate_and_configure_types(string $engageorigin): array {
        global $CFG;
        require_once($CFG->dirroot . '/mod/lti/locallib.php');
        $matched = [];
        foreach (self::find_types($engageorigin) as $type) {
            $matched[] = (int) $type->id;
            self::configure_type($type);
            self::activate_type($type);
        }
        return $matched;
    }

    /**
     * Set launch container to new window and make the tool visible in the activity chooser.
     *
     * @param \stdClass $type The lti_types record.
     */
    private static function configure_type(\stdClass $type): void {
        global $DB;
        $config = $DB->get_record('lti_types_config', ['typeid' => $type->id, 'name' => 'launchcontainer']);
        if ($config) {
            $DB->set_field('lti_types_config', 'value', LTI_LAUNCH_CONTAINER_WINDOW, ['id' => $config->id]);
        } else {
            $DB->insert_record('lti_types_config', (object) [
                'typeid' => $type->id,
                'name' => 'launchcontainer',
                'value' => LTI_LAUNCH_CONTAINER_WINDOW,
            ]);
        }
        $DB->update_record('lti_types', (object) [
            'id' => $type->id,
            'coursevisible' => LTI_COURSEVISIBLE_ACTIVITYCHOOSER,
            'timemodified' => time(),
        ]);
    }

    /**
     * Move a pending LTI tool type into the configured (active) state.
     *
     * @param \stdClass $type The lti_types record.
     */
    private static function activate_type(\stdClass $type): void {
        global $DB;
        if ((int) $type->state === LTI_TOOL_STATE_PENDING) {
            $DB->update_record('lti_types', (object) [
                'id' => $type->id,
                'state' => LTI_TOOL_STATE_CONFIGURED,
                'timemodified' => time(),
            ]);
        }
    }

    /**
     * The origin part of a URL, for comparing against the configured Engage origin.
     *
     * @param string $url An absolute URL.
     * @return string The URL reduced to scheme, host and optional port; empty if unparseable.
     */
    private static function origin_of(string $url): string {
        $parts = parse_url($url);
        if ($parts === false || empty($parts['scheme']) || empty($parts['host'])) {
            return '';
        }
        return $parts['scheme'] . '://' . $parts['host'] . (isset($parts['port']) ? ':' . $parts['port'] : '');
    }
}
