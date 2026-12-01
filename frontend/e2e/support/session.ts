import { expect, type Page } from "@playwright/test";

/*
 * Sign-in and lookup helpers shared by the specs that drive the Campus edX fake OAuth provider
 * directly (not through an LTI launch).
 */

/** Seeded personas on the fake Campus edX provider. */
export type Persona = "Learner" | "Instructor" | "Officer" | "Admin";

/**
 * Signs in through the fake Campus edX provider as a seeded persona.
 *
 * @param page - Page to sign in on.
 * @param persona - Persona button label suffix, e.g. "Learner".
 * @param next - Path to land on after sign-in.
 */
export async function signInAs(page: Page, persona: Persona, next: string): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("link", { name: /Sign in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
}

/**
 * Finds the profile path of a space the signed-in user belongs to, by its name.
 *
 * @param page - Page that is already signed in.
 * @param name - Display name of the space.
 * @returns The `/clubs/<slug>` path of that space.
 */
export async function spacePathByName(page: Page, name: string): Promise<string> {
  const response = await page.request.get("/api/v1/me/involvement/");
  const body = (await response.json()) as {
    memberships: { organization: { slug: string; name: string } }[];
  };
  const match = body.memberships.find((membership) => membership.organization.name === name);
  if (!match) {
    throw new Error(`The signed-in user has no membership named "${name}"`);
  }
  return `/clubs/${match.organization.slug}`;
}
