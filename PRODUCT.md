# Product brief

Engage is an LMS-agnostic campus companion: students find and join clubs, RSVP to events and
check in, and see their own activity. Officers and staff manage clubs and events. It is launched
from Open edX first, then Moodle and Canvas, and always opens in its own browser tab (owner
decision O1), so it shows its own course context and a way back to the LMS.

Full rationale, evidence and phasing: `docs/UI_REVAMP_PLAN.md`.

## Register

- **Mode**: impeccable Operate mode (app UI). Scanability, consistency and native expectations
  outrank expression.
- **Users**: students first (a first-year on a phone, in a hurry, possibly outdoors); officers and
  staff second, using the same components at higher density.
- **Tone**: plain, calm, task-first. Sentence case, verbs for actions ("Join club", "Check in"),
  errors say what happened and what to do. No marketing copy, no jargon ("official pass", "PKCE").
- **Non-goals**: a distinctive brand identity (familiarity beats novelty), copying one LMS,
  adopting an LMS component library (Paragon, Instructure UI), new features, API changes.

## What a student must be able to do unaided

1. Find a club and join it (or see "Request pending").
2. RSVP to an event and see "You're going".
3. Check in with a 6-digit code, one-handed on a phone.
4. See their clubs and attended events under "My activity".
5. Always know which course they are in and how to return to the LMS.

## Navigation

Three labelled destinations in one place at all sizes: **Clubs**, **Events**, **My activity**
(owner decision O3). At most two levels deep. Officer tools sit behind "Manage" or an "Officer
tools" section and never appear above a student's primary action.

## Owner decisions

- **O1** Launches always open a new top-level tab; the course context bar stays compact.
- **O2** Neutral default theme (primary `#1D5FA6`, Inter). The `openedx` preset ships first, then
  Moodle and Canvas. Institution colour and logo override any preset.
- **O3** Navigation names: Clubs / Events / My activity.
- **O4** `Organization.logo_url` and `cover_image_url` are optional; compact media row when a logo
  is set, text-only rows otherwise.
- **O5** Dark mode follows the OS only. No toggle, no stored preference.
- **O6** LMS brand values are re-stated by hand in Engage's own tokens with an attribution
  comment; brand-openedx, Moodle and Instructure packages are not vendored or installed.
- **O7** Moodle and Canvas values come from primary sources (2026-11-03) but stay marked unverified
  until checked against a real install.

## Accessibility

WCAG 2.2 AA is a floor. Status is always text plus icon, never colour alone. Touch targets are
designed to 44px. Reduced motion is honoured. The check-in code accepts paste and autofill.
