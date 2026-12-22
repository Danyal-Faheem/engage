/**
 * Public Accessibility Statement page (/accessibility).
 *
 * Accessible both signed-out and signed-in without triggering a login redirect.
 */

import type React from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { Header } from "../shell/Header";

/**
 * Accessibility statement documenting WCAG 2.2 AA target, automated verification scope,
 * keyboard behavior, known limitations, and operator contact guidance.
 *
 * @returns The accessibility statement page.
 */
export const AccessibilityPage: React.FC = () => {
  const { status, user, isLoading } = useAuth();
  // No answer is not "signed out", so that state offers no sign-in links.
  const isUnreachable = status === "unreachable";
  const brand = useBrand();

  const content = (
    <div className="mx-auto max-w-3xl space-y-8">
      <div>
        <h1 className="text-title text-text">Accessibility statement</h1>
        <p className="mt-1 text-body text-muted">
          Our commitment to making {brand.name} usable for every learner, club officer, and staff
          member.
        </p>
      </div>

      <section aria-labelledby="a11y-standard-heading" className="space-y-2">
        <h2 id="a11y-standard-heading" className="text-heading text-text">
          Conformance target
        </h2>
        <p className="text-body text-text">
          {brand.name} targets conformance with the Web Content Accessibility Guidelines (WCAG) 2.2
          at Level AA. Interfaces are built mobile-first (375 px) with 16 px base body text, 44 px
          minimum touch targets on primary controls, visible focus indicators, and text-plus-icon
          status labels so status is never conveyed by colour alone.
        </p>
      </section>

      <section aria-labelledby="a11y-keyboard-heading" className="space-y-2">
        <h2 id="a11y-keyboard-heading" className="text-heading text-text">
          Keyboard navigation and motion
        </h2>
        <ul className="list-disc space-y-1.5 pl-5 text-body text-text">
          <li>
            All primary navigation tabs, menus, dialogs, forms, and lists are operable using a
            keyboard alone (
            <kbd className="rounded-badge border border-border px-1.5 py-0.5 text-small">Tab</kbd>,{" "}
            <kbd className="rounded-badge border border-border px-1.5 py-0.5 text-small">
              Shift+Tab
            </kbd>
            , arrow keys in menus and tabs,{" "}
            <kbd className="rounded-badge border border-border px-1.5 py-0.5 text-small">Enter</kbd>
            , and{" "}
            <kbd className="rounded-badge border border-border px-1.5 py-0.5 text-small">
              Escape
            </kbd>
            ).
          </li>
          <li>
            Modals and bottom sheets trap focus while open, restore focus when closed, and provide a
            visible Close button alongside drag-to-dismiss on touch screens.
          </li>
          <li>
            Animations respect the operating system{" "}
            <code className="font-mono text-small">prefers-reduced-motion</code> setting, disabling
            non-essential motion automatically.
          </li>
          <li>
            Dark appearance follows the operating system{" "}
            <code className="font-mono text-small">prefers-color-scheme</code> setting without
            requiring an extra toggle.
          </li>
        </ul>
      </section>

      <section aria-labelledby="a11y-testing-heading" className="space-y-2">
        <h2 id="a11y-testing-heading" className="text-heading text-text">
          Automated and manual verification
        </h2>
        <p className="text-body text-text">
          Every release is checked with automated Playwright and axe-core audits (
          <code className="font-mono text-small">wcag2a</code>,{" "}
          <code className="font-mono text-small">wcag2aa</code>,{" "}
          <code className="font-mono text-small">wcag21a</code>,{" "}
          <code className="font-mono text-small">wcag21aa</code>) across Chromium, Firefox, and
          WebKit at mobile and desktop viewports, alongside design-token contrast checks enforcing
          at least 4.5:1 for text and 3:1 for UI controls across light, dark, and LMS themes.
        </p>
      </section>

      <section aria-labelledby="a11y-limits-heading" className="space-y-2">
        <h2 id="a11y-limits-heading" className="text-heading text-text">
          Known limitations
        </h2>
        <ul className="list-disc space-y-1.5 pl-5 text-body text-text">
          <li>
            External identity provider sign-in screens and LMS-hosted containers (such as an LMS
            course iframe or modal picker wrapper) are controlled by your institution’s LMS or SSO
            provider.
          </li>
          <li>
            Automated axe rules verify programmatic conformance and contrast, while full manual
            screen-reader walkthroughs across every LMS theme preset remain ongoing.
          </li>
        </ul>
      </section>

      <section aria-labelledby="a11y-contact-heading" className="space-y-2">
        <h2 id="a11y-contact-heading" className="text-heading text-text">
          Feedback and support
        </h2>
        <p className="text-body text-text">
          If you encounter an accessibility barrier or need course or club information in an
          alternative format, contact your institution’s {brand.name} administrator or campus
          disability support office.
        </p>
      </section>
    </div>
  );

  return (
    <div className="min-h-screen bg-surface-subtle text-text flex flex-col antialiased">
      {isLoading || isUnreachable ? (
        <header className="w-full border-b border-border bg-surface">
          <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
            <Link
              to="/"
              className="inline-flex min-h-11 items-center text-heading font-bold tracking-tight text-text"
            >
              {brand.name}
            </Link>
          </div>
        </header>
      ) : user ? (
        <Header />
      ) : (
        <header className="w-full border-b border-border bg-surface">
          <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
            <Link
              to="/"
              className="inline-flex min-h-11 items-center text-heading font-bold tracking-tight text-text"
            >
              {brand.name}
            </Link>
            <Link
              to="/login"
              className="inline-flex min-h-11 items-center text-small font-semibold text-link underline-offset-4 hover:underline"
            >
              Sign in
            </Link>
          </div>
        </header>
      )}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 pb-16">
        {content}
      </main>
      <footer className="border-t border-border bg-surface py-4">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 text-small text-muted sm:px-6 lg:px-8">
          <span>{brand.name}</span>
          <Link
            to={user || isUnreachable ? "/" : "/login"}
            className="inline-flex min-h-11 items-center text-link underline-offset-4 hover:underline"
          >
            {user || isUnreachable ? "Back to directory" : "Back to sign in"}
          </Link>
        </div>
      </footer>
    </div>
  );
};
