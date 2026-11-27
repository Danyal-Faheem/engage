# Accessibility Conformance Report (VPAT 2.5 / WCAG 2.2 AA)

- **Product:** Engage Campus Companion (React SPA + Django Service)
- **Conformance Target:** WCAG 2.2 Level A & AA
- **Evaluation Methods:**
  - Automated Playwright + `@axe-core/playwright` scans (`wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`) across Chromium, Firefox, and WebKit at `375x812` and `1280x720` viewports.
  - Automated design-token contrast unit verification (`4.5:1` minimum for normal text, `3:1` minimum for UI controls and graphical boundaries) across light, OS-driven dark, and LMS presets (`neutral`, `openedx`, `moodle`, `canvas`).
  - Automated keyboard navigation & focus-management Playwright checks (`shell.spec.ts`: arrow-key menus, `Escape` closing, `Shift+Tab` sticky-header clearance via `scroll-padding-top`).
- **Scope Note:** Embedded LMS frames (e.g., Moodle's modal container around the Deep Linking picker) and upstream institutional SSO/LMS login pages are controlled by the host LMS and excluded from Engage's conformance boundary.

## Summary Table (WCAG 2.2 Level A & AA)

| Criterion | Conformance Level | Remarks & Evidence |
|---|---|---|
| **1.1.1 Non-text Content (A)** | Supports | Decorative icons carry `aria-hidden="true"`; organization logos use meaningful `alt` text or decorative fallback when accompanied by visible names. |
| **1.3.1 Info and Relationships (A)** | Supports | Semantic landmarks (`header`, `nav`, `main`, `footer`), heading hierarchy (`h1`–`h3`), `FormField` `label`/`aria-describedby` wiring, and native lists/tables. |
| **1.4.1 Use of Color (A)** | Supports | `StatusBadge` and `Alert` components pair colour with visible status text and distinct icons; underline tabs mark active state with border + `aria-current="page"`. |
| **1.4.3 Contrast (Minimum) (AA)** | Supports | Enforced by automated token contrast tests across all semantic pairs in light/dark modes and LMS presets (`>= 4.5:1` text). |
| **1.4.4 Resize Text (AA)** | Supports | Base 16 px root typography with `rem` scaling and responsive wrapping tested down to 320 px / 375 px without horizontal overflow. |
| **1.4.10 Reflow (AA)** | Supports | Mobile-first responsive layouts tested at 375 px and 320 px (`shell.spec.ts`) with zero horizontal page scroll. |
| **1.4.11 Non-text Contrast (AA)** | Supports | Control borders (`--color-control`), focus rings (`--color-focus`), and badges meet `>= 3:1` contrast against adjacent surfaces. |
| **2.1.1 Keyboard (A)** | Supports | All interactive tabs, menus, forms, modals, and links are keyboard operable (`Tab`, arrow keys, `Enter`, `Escape`). |
| **2.1.2 No Keyboard Trap (A)** | Supports | Modals trap focus only while open and restore focus to the trigger upon `Escape` or Close button activation. |
| **2.4.3 Focus Order (A)** | Supports | Logical DOM order; `scroll-padding-top` and `scroll-margin-top` keep focused controls clear of the sticky header (`shell.spec.ts`). |
| **2.4.7 Focus Visible (AA)** | Supports | Global dual-ring visible focus styles on all interactive elements. |
| **2.5.7 Dragging Movements (AA)** | Supports | Mobile bottom sheets support drag-to-dismiss and always include a visible `Close` button alternative. |
| **2.5.8 Target Size (Minimum) (AA)** | Supports | Primary controls, navigation tabs, menu items, and footer links target 44 px minimum height (well above the 24 px WCAG 2.2 AA floor). |
| **3.3.1 Error Identification (A)** | Supports | Inline field errors (`aria-invalid="true"`, `aria-describedby`) and `Alert` (`role="alert"`) identify errors in plain language. |
| **3.3.2 Labels or Instructions (A)** | Supports | All inputs use visible labels and optional hint text via `FormField`. |
| **4.1.2 Name, Role, Value (A)** | Supports | Native controls, explicit `role="switch"` / `role="menu"` / `role="menuitem"` ARIA attributes, and `aria-current="page"`; verified by axe-core. |
| **4.1.3 Status Messages (AA)** | Supports | Dynamic error/confirmation feedback uses `role="alert"` (`Alert`) and `aria-live` status regions. |
| **2.3.3 Animation from Interactions (AAA, respected)** | Supports | `MotionConfig reducedMotion="user"` and global CSS `prefers-reduced-motion` rule disable non-essential springs and transitions. |

## Known Limitations & Roadmap

1. **Manual Assistive-Technology Coverage:** Automated axe-core and keyboard Playwright tests run on every change, while full manual screen-reader audits (VoiceOver, NVDA, JAWS) across all LMS theme presets are ongoing.
2. **Host LMS Containers:** Third-party LMS login pages and LMS-controlled iframe containers lie outside Engage's DOM and styling control.
3. **Contact Guidance:** Deployed institutions expose their local support contact; operators should direct learners and staff to their campus Engage administrator or accessibility office via `/accessibility`.
