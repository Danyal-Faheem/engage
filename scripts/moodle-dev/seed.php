<?php
// Seeds the local development Moodle: one demo course, a teacher, two students, a group and a
// cohort. All users are fake. Idempotent. Run inside the webserver container with
// `php < seed.php` and MOODLE_DEV_USER_PASSWORD set; prints one JSON line with the ids.
// SPDX-License-Identifier: GPL-3.0-or-later

define('CLI_SCRIPT', true);
require('/var/www/html/config.php');
require_once($CFG->dirroot . '/user/lib.php');
require_once($CFG->dirroot . '/course/lib.php');
require_once($CFG->dirroot . '/group/lib.php');
require_once($CFG->dirroot . '/cohort/lib.php');
require_once($CFG->libdir . '/enrollib.php');

\core\session\manager::set_user(get_admin());

$password = getenv('MOODLE_DEV_USER_PASSWORD');
if (!$password) {
    fwrite(STDERR, "MOODLE_DEV_USER_PASSWORD is required\n");
    exit(1);
}

/**
 * Returns the user with this username, creating it (with the given password) when missing.
 */
function dev_user(string $username, string $first, string $last, string $password): stdClass {
    global $DB, $CFG;
    if ($user = $DB->get_record('user', ['username' => $username])) {
        return $user;
    }
    $user = new stdClass();
    $user->username = $username;
    $user->firstname = $first;
    $user->lastname = $last;
    $user->email = $username . '@example.com';
    $user->password = hash_internal_user_password($password);
    $user->auth = 'manual';
    $user->confirmed = 1;
    $user->mnethostid = $CFG->mnet_localhost_id;
    $user->lang = 'en';
    $id = user_create_user($user, false, false);
    return $DB->get_record('user', ['id' => $id], '*', MUST_EXIST);
}

$teacher = dev_user('teacher1', 'Tessa', 'Teacher', $password);
$students = [
    dev_user('student1', 'Sam', 'Student', $password),
    dev_user('student2', 'Sue', 'Student', $password),
];

if (!$course = $DB->get_record('course', ['shortname' => 'DEMO101'])) {
    $course = create_course((object) [
        'fullname' => 'Engage Demo Course', 'shortname' => 'DEMO101', 'category' => 1,
        'summary' => 'Demo course for the local Engage stack', 'format' => 'topics', 'visible' => 1,
    ]);
}
$manual = enrol_get_plugin('manual');
$instance = $DB->get_record('enrol', ['courseid' => $course->id, 'enrol' => 'manual'], '*', MUST_EXIST);
$teacherrole = $DB->get_record('role', ['shortname' => 'editingteacher'], '*', MUST_EXIST);
$studentrole = $DB->get_record('role', ['shortname' => 'student'], '*', MUST_EXIST);
$manual->enrol_user($instance, $teacher->id, $teacherrole->id);
foreach ($students as $student) {
    $manual->enrol_user($instance, $student->id, $studentrole->id);
}

if (!$group = $DB->get_record('groups', ['courseid' => $course->id, 'name' => 'Study Group'])) {
    $groupid = groups_create_group((object) ['courseid' => $course->id, 'name' => 'Study Group',
        'description' => '', 'descriptionformat' => FORMAT_HTML]);
    $group = $DB->get_record('groups', ['id' => $groupid], '*', MUST_EXIST);
}
foreach ($students as $student) {
    groups_add_member($group->id, $student->id);
}

if (!$cohort = $DB->get_record('cohort', ['idnumber' => 'demo-cohort'])) {
    $cohortid = cohort_add_cohort((object) [
        'contextid' => context_system::instance()->id, 'name' => 'Demo Cohort',
        'idnumber' => 'demo-cohort', 'description' => '', 'descriptionformat' => FORMAT_HTML,
        'visible' => 1, 'component' => '',
    ]);
    $cohort = $DB->get_record('cohort', ['id' => $cohortid], '*', MUST_EXIST);
}
foreach ($students as $student) {
    cohort_add_member($cohort->id, $student->id);
}

// First-visit user tours cover the page and get in the way of a demo, so switch them off.
if ($DB->get_manager()->table_exists('tool_usertours_tours')) {
    $DB->set_field('tool_usertours_tours', 'enabled', 0);
}

echo json_encode(['course_id' => (int) $course->id, 'cohort_id' => (int) $cohort->id]), "\n";
