import { expect, test } from "@playwright/test";

test.describe("Open edX LTI 1.3 Iframe Embedding Simulation", () => {
  test("mounts inside Open edX course iframe for a signed-in learner and hides dev switcher", async ({
    page,
  }) => {
    // Sign in at the top level first. setContent keeps this page's localhost origin, so the
    // iframe is same-site and carries the session cookie; an anonymous iframe shows /login.
    await page.goto("/login?next=/");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();
    await expect(page.getByTestId("user-menu")).toBeVisible();

    // 1. Simulate an Open edX LMS parent page hosting Engage inside an <iframe>
    await page.setContent(`
      <!DOCTYPE html>
      <html lang="en">
      <head>
        <meta charset="UTF-8">
        <title>Open edX Courseware Simulation</title>
        <style>
          body {
            margin: 0;
            padding: 0;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: #f8fafc;
          }
          .openedx-navbar {
            background: #00262b;
            color: #ffffff;
            padding: 12px 24px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
          }
          .openedx-brand {
            font-size: 16px;
            font-weight: 700;
            letter-spacing: -0.02em;
          }
          .openedx-user {
            font-size: 13px;
            opacity: 0.85;
          }
          .course-container {
            max-width: 1200px;
            margin: 24px auto;
            padding: 0 16px;
          }
          .course-breadcrumb {
            font-size: 13px;
            color: #64748b;
            margin-bottom: 12px;
          }
          .course-card {
            background: #ffffff;
            border-radius: 12px;
            border: 1px solid #e2e8f0;
            box-shadow: 0 2px 8px rgba(0,0,0,0.04);
            overflow: hidden;
          }
          .course-card-header {
            padding: 16px 20px;
            background: #f1f5f9;
            border-bottom: 1px solid #e2e8f0;
            font-size: 14px;
            font-weight: 600;
            color: #1e293b;
          }
          .iframe-wrapper {
            position: relative;
            width: 100%;
            height: 720px;
          }
          iframe {
            width: 100%;
            height: 100%;
            border: none;
          }
        </style>
      </head>
      <body>
        <header class="openedx-navbar">
          <div class="openedx-brand">edX Learning Platform • Courseware</div>
          <div class="openedx-user">Signed in as: Alex Rivera (Student)</div>
        </header>

        <main class="course-container">
          <div class="course-breadcrumb">Courses &gt; CS101 Introduction to Computing &gt; Student Engagement Tool</div>
          
          <div class="course-card">
            <div class="course-card-header">
              LTI 1.3 Interactive Component: Campus Student Clubs &amp; Activities
            </div>
            <div class="iframe-wrapper">
              <iframe id="engage-lti-frame" src="http://localhost:5173/" allow="camera; clipboard-write"></iframe>
            </div>
          </div>
        </main>
      </body>
      </html>
    `);

    // 2. Locate the embedded iframe
    const iframeElement = page.frameLocator("#engage-lti-frame");

    // 3. Wait for the Engage application to render inside the iframe
    await expect(iframeElement.locator("header")).toBeVisible({ timeout: 15000 });
    await expect(iframeElement.getByText("Engage", { exact: false })).toBeVisible();

    // 4. Verify that the floating Dev Persona Switcher is automatically HIDDEN inside the iframe
    const devSwitcher = iframeElement.getByRole("region", {
      name: /Developer Persona Switcher/i,
    });
    await expect(devSwitcher).not.toBeVisible();

    // 5. Test navigation within the Open edX iframe
    const eventsTab = iframeElement
      .getByRole("navigation", { name: "Primary" })
      .getByRole("link", { name: "Events", exact: true });
    await expect(eventsTab).toBeVisible();
    await eventsTab.click();

    await expect(iframeElement.getByRole("heading", { name: "Events", exact: true })).toBeVisible();

    // 6. Capture full screenshot showing the Open edX parent frame wrapping the Engage app
    await page.screenshot({
      path: "test-results/screenshots/07-openedx-lti-iframe.png",
      fullPage: true,
    });
  });
});
