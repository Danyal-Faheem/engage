<?php
// Seeds the e2e Moodle site: one course, a teacher, three active students, two groups and a
// cohort. All users are fake. Run inside the webserver container: `php < seed_moodle.php`.
// SPDX-License-Identifier: GPL-3.0-or-later

define('CLI_SCRIPT', true);
require('/var/www/html/config.php');
require_once($CFG->dirroot . '/user/lib.php');
require_once($CFG->dirroot . '/course/lib.php');
require_once($CFG->dirroot . '/group/lib.php');
require_once($CFG->dirroot . '/cohort/lib.php');
require_once($CFG->libdir . '/enrollib.php');

\core\session\manager::set_user(get_admin());

$password = getenv('MOODLE_E2E_USER_PASSWORD');
if (!$password) {
    fwrite(STDERR, "MOODLE_E2E_USER_PASSWORD is required\n");
    exit(1);
}

function e2e_user(string $username, string $first, string $last, string $password): stdClass {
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

$teacher = e2e_user('e2e_teacher', 'Tessa', 'Teacher', $password);
$students = [
    e2e_user('e2e_s1', 'Sam', 'One', $password),
    e2e_user('e2e_s2', 'Sue', 'Two', $password),
    e2e_user('e2e_s3', 'Sid', 'Three', $password),
];

if (!$course = $DB->get_record('course', ['shortname' => 'E2E101'])) {
    $course = create_course((object) [
        'fullname' => 'E2E Course 101', 'shortname' => 'E2E101', 'category' => 1,
        'summary' => 'End to end course', 'format' => 'topics', 'visible' => 1,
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

function e2e_group(int $courseid, string $name): stdClass {
    global $DB;
    if ($group = $DB->get_record('groups', ['courseid' => $courseid, 'name' => $name])) {
        return $group;
    }
    $id = groups_create_group((object) ['courseid' => $courseid, 'name' => $name,
        'description' => '', 'descriptionformat' => FORMAT_HTML]);
    return $DB->get_record('groups', ['id' => $id], '*', MUST_EXIST);
}
$groupa = e2e_group($course->id, 'Group A');
$groupb = e2e_group($course->id, 'Group B');
groups_add_member($groupa->id, $students[0]->id);
groups_add_member($groupa->id, $students[1]->id);
groups_add_member($groupb->id, $students[2]->id);

if (!$cohort = $DB->get_record('cohort', ['idnumber' => 'e2e-cohort'])) {
    $cohortid = cohort_add_cohort((object) [
        'contextid' => context_system::instance()->id, 'name' => 'E2E Cohort',
        'idnumber' => 'e2e-cohort', 'description' => '', 'descriptionformat' => FORMAT_HTML,
        'visible' => 1, 'component' => '',
    ]);
    $cohort = $DB->get_record('cohort', ['id' => $cohortid], '*', MUST_EXIST);
}
cohort_add_member($cohort->id, $students[0]->id);
cohort_add_member($cohort->id, $students[1]->id);

echo json_encode(['course_id' => (int) $course->id, 'cohort_id' => (int) $cohort->id,
    'user_ids' => array_map(fn($u) => (int) $u->id, array_merge([$teacher], $students))]), "\n";
