import { type BrowserContext, expect, type Page } from "@playwright/test";

/*
 * Drives real LTI launches through the test platform (service/src/engage/fake_lms). The course page
 * starts a third-party initiated login at Engage in a new tab, exactly as an LMS does. Engage then
 * validates a signed id_token, and the fake OAuth provider signs the persona in.
 */

/** Course space created from the demo course (its name is the course title). */
export const COURSE_SPACE_NAME = "Intro to Robotics";
/** Cohort space created from the demo cohort. */
export const COHORT_SPACE_NAME = "ROBO101 · Cohort A";
/** Robotics club that the demo classmates have joined. */
export const CLUB_NAME = "Robotics & Autonomous Systems Society";
/** Seeded course event, three days ahead of the seed run. */
export const COURSE_EVENT_NAME = "Robotics Lab 1: Sensors and State";

export const LINK_LEARNER_LAUNCH = "Open Intro to Robotics as learner";
export const LINK_DEEP_LINK = "Add content to Intro to Robotics";
export const LINK_DEEP_LINK_MULTIPLE = "Add several items to Intro to Robotics";
export const SECOND_COURSE_KEY = "course-v1:Engage+DATA101+2026_T1";
export const SECOND_COURSE_NAME = "Introduction to Data Science";

const CONTEXT_PATH = /\/c\/[0-9a-f-]{36}\/$/;
const DEEP_LINK_PATH = /\/deep-link\/[0-9a-f-]{36}$/;

/**
 * Starts a launch from the test course page in a new tab and signs in on the fake OAuth provider.
 *
 * Use a fresh browser context for each launch. A context that is already signed in skips the
 * provider, so the sign-in step below would never appear.
 *
 * @param context - Browser context that holds the launch session.
 * @param linkName - Accessible name of the launch link on the test course page.
 * @param persona - Persona button on the fake OAuth provider.
 * @param landing - URL the new tab must reach once the launch completes.
 * @returns The new tab, on the landing page.
 */
async function launch(
  context: BrowserContext,
  linkName: string,
  persona: "Learner" | "Instructor",
  landing: RegExp,
): Promise<Page> {
  const course = await context.newPage();
  await course.goto("/fake_lms/");
  const [tab] = await Promise.all([
    context.waitForEvent("page"),
    course.getByRole("link", { name: linkName }).click(),
  ]);
  await tab.getByRole("button", { name: `Sign In as ${persona}` }).click();
  await tab.waitForURL(landing);
  await course.close();
  return tab;
}

/**
 * Launches the course resource as the learner, which lands on the course context home.
 *
 * @param context - Fresh browser context.
 * @returns The new tab, showing `/c/<context>/`.
 */
export async function launchCourseAsLearner(context: BrowserContext): Promise<Page> {
  const tab = await launch(context, LINK_LEARNER_LAUNCH, "Learner", CONTEXT_PATH);
  await expect(tab.getByTestId("user-menu")).toBeVisible();
  return tab;
}

/**
 * Launches another course through LTI in a context where the learner is already signed in.
 *
 * @param context - Browser context holding the existing Engage login.
 * @param courseKey - Fake LMS course key to launch.
 * @returns The new tab, showing the course context home.
 */
export async function launchCourseAsSignedInLearner(
  context: BrowserContext,
  courseKey: string,
): Promise<Page> {
  const tab = await context.newPage();
  const query = new URLSearchParams({ persona: "learner", kind: "resource", course: courseKey });
  await tab.goto(`/fake_lms/launch/?${query.toString()}`);
  await tab.waitForURL(CONTEXT_PATH);
  await expect(tab.getByTestId("user-menu")).toBeVisible();
  return tab;
}

/**
 * Launches a course that Engage does not mirror, which lands on the plain course directory.
 *
 * @param context - Fresh browser context.
 * @returns The new tab, showing `/c/<context>/`.
 */
export async function launchUnmirroredCourseAsLearner(context: BrowserContext): Promise<Page> {
  const tab = await launch(
    context,
    "Open CS101 Introduction to Computing as learner",
    "Learner",
    CONTEXT_PATH,
  );
  await expect(tab.getByTestId("user-menu")).toBeVisible();
  return tab;
}

/**
 * Starts a resource launch that carries a custom `engage_target`, the way an LMS launches a content
 * item that a Deep Linking response created. The launch opens in a new tab and signs in on the fake
 * provider, so it needs a fresh browser context.
 *
 * @param context - Fresh browser context.
 * @param engageTarget - Value of the custom `engage_target` parameter, such as `org:<uuid>`.
 * @param landing - URL the new tab must reach once the launch completes.
 * @returns The new tab, on the landing page.
 */
export async function launchResourceWithTargetAsLearner(
  context: BrowserContext,
  engageTarget: string,
  landing: RegExp,
): Promise<Page> {
  const tab = await context.newPage();
  const query = new URLSearchParams({
    persona: "learner",
    kind: "resource",
    engage_target: engageTarget,
  });
  await tab.goto(`/fake_lms/launch/?${query.toString()}`);
  await tab.getByRole("button", { name: "Sign In as Learner" }).click();
  await tab.waitForURL(landing);
  await expect(tab.getByTestId("user-menu")).toBeVisible();
  return tab;
}

/**
 * Launches the course resource as the instructor, which lands on the course context home. The test
 * course page has no link for this launch, so it starts from its address.
 *
 * @param context - Fresh browser context.
 * @returns The new tab, showing `/c/<context>/`.
 */
export async function launchCourseAsInstructor(context: BrowserContext): Promise<Page> {
  const tab = await context.newPage();
  await tab.goto("/fake_lms/launch/?persona=instructor&kind=resource");
  await tab.getByRole("button", { name: "Sign In as Instructor" }).click();
  await tab.waitForURL(CONTEXT_PATH);
  await expect(tab.getByTestId("user-menu")).toBeVisible();
  return tab;
}

/**
 * Starts a deep linking request as the instructor, which lands on the picker.
 *
 * @param context - Fresh browser context.
 * @param multiple - Whether the platform allows several items (accept_multiple).
 * @returns The new tab, on `/deep-link/<session>`.
 */
export async function launchDeepLinkAsInstructor(
  context: BrowserContext,
  multiple = false,
): Promise<Page> {
  const linkName = multiple ? LINK_DEEP_LINK_MULTIPLE : LINK_DEEP_LINK;
  return launch(context, linkName, "Instructor", DEEP_LINK_PATH);
}
