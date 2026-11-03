<?php
// Adds one Engage LTI activity to the demo course. Idempotent. Run after the Engage tool has been
// registered and activated: `php < add_activity.php` with ENGAGE_URL set (the Engage origin).
// SPDX-License-Identifier: GPL-3.0-or-later

define('CLI_SCRIPT', true);
require('/var/www/html/config.php');
require_once($CFG->dirroot . '/course/lib.php');
require_once($CFG->dirroot . '/course/modlib.php');
require_once($CFG->dirroot . '/mod/lti/locallib.php');

\core\session\manager::set_user(get_admin());

$origin = rtrim((string) getenv('ENGAGE_URL'), '/');
$course = $DB->get_record('course', ['shortname' => 'DEMO101'], '*', MUST_EXIST);
$types = $DB->get_records_select('lti_types', 'state = 1 AND ' . $DB->sql_like('baseurl', ':b'),
    ['b' => $DB->sql_like_escape($origin) . '%'], 'id DESC');
if (!$types) {
    fwrite(STDERR, "No active LTI tool for $origin; register and activate it first.\n");
    exit(1);
}
$type = reset($types);
if ($DB->record_exists('lti', ['course' => $course->id, 'typeid' => $type->id])) {
    echo json_encode(['activity' => 'exists', 'typeid' => (int) $type->id]), "\n";
    exit(0);
}

$info = new stdClass();
$info->modulename = 'lti';
$info->module = $DB->get_field('modules', 'id', ['name' => 'lti'], MUST_EXIST);
$info->add = 'lti';
$info->course = $course->id;
$info->section = 0;
$info->visible = 1;
$info->name = 'Engage';
$info->intro = 'Open the Engage space for this course.';
$info->introformat = FORMAT_HTML;
$info->showdescription = 0;
$info->typeid = $type->id;
$info->toolurl = '';
$info->securetoolurl = '';
$info->instructorchoicesendname = 1;
$info->instructorchoicesendemailaddr = 1;
$info->instructorchoiceacceptgrades = 0;
$info->launchcontainer = LTI_LAUNCH_CONTAINER_DEFAULT;
$info->cmidnumber = '';
$info = add_moduleinfo($info, $course);
echo json_encode(['activity' => 'created', 'cmid' => (int) $info->coursemodule]), "\n";
