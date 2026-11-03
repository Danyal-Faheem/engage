# Engage UI revamp plan: neutral, student-first look; Apple-fluid feel

Status: proposal with recorded owner decisions (section 16). Nothing under `frontend/`, `service/` or `AGENTS.md` was changed by this audit.
Audit date: 2026-11-03. Revised 2026-11-03 (LMS-neutral base, student-first, Moodle/Canvas research). Evidence screenshots: Appendix A. Sources: Appendix B.

Legend used throughout: **[V]** verified against a primary source or by running code in this repo/stack;
**[O]** observed in the live Tutor/Indigo install on this machine; **[U]** unverified or inferred, must be checked before relying on it.

---

## 1. Executive verdict

**The current UI reads as generic "AI product UI", and it is not built around what a student needs to do.** The functional UI is competent (focus management in `Modal.tsx`, `MotionConfig reducedMotion="user"` in `App.tsx:87`, axe tests in e2e), but the visual language is a 2024-era startup template: warm-grey "stone" neutrals, near-black primary buttons, pill tabs in a tray, pill filter chips, 16-24px radii, ghost-card shadows, an icon in a rounded square for the brand, an "official pass" ID card, uppercase tracked section labels and marketing subheads. Body text is 14px (`index.css`, see table), small for phones, and the primary action on a screen is not visually distinct from the rest.

Engage is launched from several LMSs (Open edX first, then Moodle and Canvas), so the fix is **not** to copy one LMS. The target is a **neutral, simple base** built from what the three LMSs share, plus a **thin preset** per LMS (brand colour, font, radius), with the institution's logo and colour overriding any preset.

Evidence **[O]** (live stack, Open edX Indigo theme, computed styles from the learner dashboard). Used only to show that the current UI is also visibly foreign next to a real LMS, and as the source of the Open edX preset values (section 7.5):

| Property | Open edX learner dashboard | Engage today |
|---|---|---|
| Primary action colour | `#15376d` navy (`--pgn-color-primary-base`), button radius 6px, height 30px, 14px/500 | `stone-900` near-black (`Button.tsx:35`), `rounded-xl` 12px (`Button.tsx:48-50`), 14px/500 |
| Type | Inter; page title 24px/700, body/links 16px, buttons 14px/500, meta 12px [O, visible elements only] | SF Pro/system stack (`index.css:5-7`), 14px body, H1 30px/800 |
| Page background | `#fff`, content on white, 1px/15% borders | `stone-50` page, white cards, 1px stone borders, soft shadows |
| Card | radius 8px, `0 0 0 1px rgba(0,0,0,.15)` | `rounded-2xl` (16px) x54 usages, `rounded-3xl` x16 [V: grep of `frontend/src`] |
| Tabs | text tabs with 2px underline (course MFE "Course / Progress / Dates") | tray of pill tabs with icons (`Header.tsx:92`, also in `EventsFeed.tsx`) |
| Header | white, 1px shadow, brand mark + text links, user menu right | white/80 + `backdrop-blur-md` (`Header.tsx:62`) |
| Dark mode | Indigo header toggle (`INDIGO_ENABLE_DARK_TOGGLE`, default true [V]) | OS `prefers-color-scheme` only via Tailwind `dark:` (442 `dark:` usages) |

Structural finding **[O]**: in this install the Engage unit in the course outline renders as **"View resource in a new window"** (screenshot `lms-unit-engage-d.png`), consistent with `document_target = "window"` in `service/src/engage/lti/models.py:233`. Learners meet Engage as a **standalone tab**, not an iframe (owner decision O1). Engage therefore needs its own "you are in course X, return to the LMS" context bar and cannot assume LMS chrome is around it. The e2e iframe fixture (`lti-openedx-iframe.spec.ts`, navbar `#00262b`) models a look the real LMS does not show; update it in Phase 11.

Counter-points (do not overcorrect): the interaction layer is mostly good (press feedback, focus trap, reduced motion). The `.glass-*` utilities in `index.css:20-40` have **zero usages** in `*.tsx` [V] (dead CSS); only 6 real `backdrop-blur` sites exist. The fix is a re-skin plus a structure and copy pass, not a rewrite.

### Goals
1. **Students first.** A learner on a phone can find, join, RSVP and check in without help (section 3.2).
2. **LMS-neutral base + thin presets.** The default looks calm and plain, not like any one LMS. Open edX, Moodle and Canvas each get a small preset (colour, font, radius). The institution's logo and colour override any preset. Components never change per LMS.
3. Keep and sharpen the Apple Fluid Interface *feel* (owner requirement): immediate press feedback, critically damped 0.35-0.4s springs, interruptibility, direct manipulation, reduced motion honoured.
4. WCAG 2.2 AA throughout; keep every existing e2e/axe test green or deliberately updated in the same PR.

### Non-goals
- No new features, no API changes (one small public theme endpoint in Phase 9).
- Not adopting Paragon, Moodle or Instructure UI components (section 5.1).
- Not removing the Apple Fluid Interface requirement.
- No distinctive brand identity: familiarity and clarity beat novelty for a campus companion.
- Staff/officer screens are not redesigned as a separate product; they are the same system at higher density (section 3.2 rule 12).

---

## 2. Two layers: LOOK vs FEEL

The plan keeps them independent so neither is sacrificed for the other.

| Layer | Source of truth | Rule |
|---|---|---|
| **LOOK** (colour, type, density, shape, nav, components, copy) | **Neutral base** (section 7) that takes what Open edX, Moodle 4.x and Canvas share (section 4.4). A **preset** (`data-theme` = `neutral\|openedx\|moodle\|canvas`) swaps a short whitelist of tokens (section 5.3). Institution colour and logo override the preset. | Simple, flat, readable. No decorative glass, gradients, oversized radii, hero cards or uppercase eyebrow labels. Only semantic tokens in components. |
| **FEEL** (press feedback, springs, interruptibility, gestures, spatial continuity, reduced motion) | Apple Fluid Interface principles as written in `AGENTS.md` | Kept exactly as before, applied to the neutral visuals. |

Decision table for every current fluid-interface pattern that contributes to the "AI" look (unchanged from the first audit; the feel is preserved, only decoration is removed):

| Current pattern (file:line) | Keep interaction? | Change visual? | Justification |
|---|---|---|---|
| `tapScale` 0.97 on buttons (`Button.tsx:56`, `motion.ts:45`) | Keep | none | Zero-latency press feedback is a pure feel feature. Keep 0.97 on buttons, 0.98 on large rows. |
| Spring modal entry (`modalDialogVariants`, `motion.ts:94`) | Keep, retune to true 0.35-0.4s | Drop scale-from-0.94 pop; y-translate + opacity (sheet-like) | Section 8 maths: today's response time is 0.31s, under the mandate. |
| Animated backdrop blur on overlay (`modalOverlayVariants` `backdropFilter` at `motion.ts:74-90`, `Modal.tsx:139`) | Keep scrim fade | **Remove blur**; flat `rgba(0,0,0,.5)` scrim | Blur is the glassmorphism tell and costs paint on low-end school laptops and phones. |
| Sticky header `bg-white/80 backdrop-blur-md` (`Header.tsx:62`) | Keep sticky | **Solid** `--color-surface` + 1px bottom border | Same affordance, no AI tell. |
| User/Manage menu popovers with blur + `rounded-2xl` (`UserMenu.tsx:169`, `ManageMenu.tsx:173`) | Keep (interruptible, keyboard) | Solid surface, `--radius-card`, 1px border + `--shadow-2` | Border plus shadow only on floating layers. |
| `cardHover` y:-3, scale 1.01 (`motion.ts:61`; `ClubCard.tsx:68`, `EventCard.tsx:75`, `MyInvolvementView.tsx:332,403`) | **Remove the lift**, keep press feedback | Hover = background tint + border darken | Hover-lift is a template tell, and moving targets hurt pointer accuracy (WCAG 2.5.8 spirit). |
| `staggerContainer/staggerItem` list reveals (`motion.ts:143-164`, `ClubDirectory.tsx`) | Remove | n/a | Non-user-triggered motion that delays content. At most one first-load skeleton-to-content crossfade. |
| `gentleSpring` / `snappySpring` | Keep, retune | n/a | Section 8. |
| Check-in digit box pop `scale [1,1.08,1]` (`CheckInModal.tsx:100`) | Keep (feedback to a keypress) | 8px boxes, primary focus ring | Answers a user action. |
| Swipe/drag on sheet (mobile) | Add | n/a | Bottom sheet with drag-to-dismiss **and** a visible Close button (WCAG 2.5.7). |

---

## 3. Design principles

### 3.1 Principles
1. **Students first, staff second.** Default design target is a first-year student on a phone, in a hurry, possibly outdoors. Officer/staff screens reuse the same components at higher density (`data-density="compact"`) and must never change the student layout.
2. **Neutral by default, LMS-flavoured by preset.** Nothing in components names an LMS or a hue. A preset changes brand colour, font, radius and (optionally) header style, nothing structural.
3. **The institution owns the brand.** Primary colour and logo come from configuration and override any preset.
4. **Task over marketing.** Page titles name the thing ("Clubs", "Events"); subheads only when they state a rule or a fact.
5. **Flat and calm.** 1px border **or** one soft shadow (never both), 4-8px radii, 16px body text, lists before tables.
6. **Colour carries meaning.** Primary for action and selection; semantic colours only for status; status is always text plus icon, never colour alone.
7. **Fluid, not flashy.** Motion answers a person's action; nothing animates by itself.
8. **Standalone-safe.** Always show course/LMS context and a way back (launches open a new window [O]).

### 3.2 Student-first rules (concrete, testable)
These are acceptance criteria for every UI PR. The Sonnet implementing agent must check them per screen.

1. **One obvious primary action per view and per row.** Exactly one filled `--color-primary` button in a given region; everything else is outline or text. Its label is the verb for the user's current state (table below). Primary actions are at least 44px tall and sit in the thumb zone on mobile (bottom of the content or a sticky bottom bar, never only in the page header).
2. **State-aware actions with visible status.** Every club row and event row shows a status label (text + icon) and the next action. Vocabulary (use exactly these words; confirm each against the service's real states before wiring and do not invent states **[U]**):

   | Situation | Status label (neutral/semantic) | Primary action |
   |---|---|---|
   | Not in club | none | **Join club** |
   | Join request awaiting officer | **Request pending** (warning, clock icon) | none (explain "An officer will review your request") |
   | Club member | **Member** (neutral, check icon) | none; "Leave club" is a secondary text action |
   | Not registered for event | none; shows `12 of 40 going` | **RSVP** |
   | Registered | **You're going** (info, calendar-check icon) | **Check in** when the check-in window is open, otherwise disabled with reason text ("Check-in opens 5:30 PM") |
   | Event at capacity | **Full** (neutral, users icon) | RSVP replaced by reason text "This event is full." (no waitlist is implied) |
   | Checked in | **Checked in** (success, check icon) | none |
   | Event cancelled / ended | **Cancelled** (danger) / **Ended** (neutral) | none |

3. **Plain language.** Sentence case, everyday words ("Sign in", "Check in", "Request pending"), no jargon ("PKCE", "ledger", "official pass"), reading level about grade 8, buttons name their action ("Join club", never "Submit"). Dates `Wed 4 Nov, 6:00-8:00 PM` with the time zone shown once per event.
4. **Shallow, predictable navigation.** Three labelled destinations (Clubs, Events, My activity) in one place at all sizes; at most two levels (destination, then a detail page with a breadcrumb). No hamburger, no icon-only nav, no nested menus for students. The same primary tabs on every page.
5. **Scannable lists.** One item per row: title (16px/600) first, then at most two meta items, then status, then action. Rows are at least 56px tall (comfortable density), left-aligned text, no multi-column grids on mobile, date headings group events.
6. **Touch and thumb.** Minimum target 44x44 CSS px for anything a student taps (WCAG 2.5.8 requires only 24; we design to 44), at least 8px between adjacent targets, no hover-only affordances, no tiny icon buttons. Check-in works one-handed: code input and submit are in the lower half of the screen.
7. **Mobile first.** Design and build at 375px first, then widen; 320px reflow without horizontal scroll; inputs 16px to avoid iOS zoom; safe-area insets respected on sticky bars (`env(safe-area-inset-bottom)`); sticky bars never hide a focused element (WCAG 2.4.11; use `scroll-padding-bottom`).
8. **Helpful empty states.** Every empty list states what is empty, why, and what to do next, with one action when the student can act (section 10, EmptyState). Example: "You haven't joined any clubs yet. Browse clubs to find one." plus [Browse clubs].
9. **Helpful errors.** Say what happened, why if known, and what to do; keep the student's input; put the message next to the field and summarise at the top for forms; always offer Retry or Back. Never show codes or stack traces. Example: "That code isn't right. Check it with the event officer and try again."
10. **Low cognitive load.** One task per screen, no more than 5-7 choices visible at once, progressive disclosure for secondary detail (officer tools, privacy detail), no wizard unless the form is longer than one screen, defaults pre-selected, no countdowns or time pressure except where the data demands it (check-in window).
11. **WCAG 2.2 AA is a floor, not a goal** (section 12): contrast, visible focus, labels, target size, no drag-only actions, no cognitive-test authentication (the check-in code may be pasted).
12. **Staff density without stealing the stage.** Officer-only tools (PIN, roster, attendance export, approve requests, create/edit/archive) live behind a clearly labelled section or tab ("Manage", "Officer tools"), are hidden from students entirely, use `data-density="compact"` (44px rows, tables allowed) and never appear above the student's primary action.

---

## 4. Reference systems (verified findings)

### 4.1 Open edX: Paragon + Indigo + brand-openedx
- Paragon: Apache-2.0 **[V]**, npm `@openedx/paragon` latest **23.23.2**, modified 2026-10-27 **[V npm]**. **Peer dependencies: `react ^16.8.6 || ^17 || ^18` (no React 19)**; dependencies include `bootstrap ^4.6.2`, `react-bootstrap ^1.6.5`, `react-table ^7`, `react-popper`, `sass`, `style-dictionary ^4.4.0` **[V npm `latest` JSON]** (the `master` `package.json` on GitHub shows 20.18.1 and is stale).
- Tokens: `--pgn-*` CSS variables; colour roles gray/light/dark/primary/brand/success/info/danger/warning plus accent-a/b, levels 100-900; fills 100, borders 200, text 500/700/900, interactive 500 default / 700 hover / 900 active; "levels 500 and above are accessible on white and 100-level backgrounds" **[V Paragon colours page]**. Engage does **not** use these names (section 5.2).
- Brand package: `@openedx/brand-openedx` 2.0.5, licence **GPL-3.0-or-later on npm vs AGPL-3.0 on its GitHub page** (conflicting, report both) **[V]**. Not vendored (O6).
- Indigo theme (Tutor plugin, **AGPL-3.0** **[V]**): `INDIGO_PRIMARY_COLOR` (default `#15376D`, **affects LMS/CMS only, not MFEs**), `INDIGO_ENABLE_DARK_TOGGLE`, `INDIGO_ENABLE_DYNAMIC_THEME`, `INDIGO_BRAND_CSS_BASE_URL`, `INDIGO_FOOTER_NAV_LINKS`; no logo setting **[V]**.
- Observed in this install **[O]** (Chromium, learner dashboard): primary `#15376d`, primary-700 `#112c57`, success `#178253`, danger `#c32d3a`, warning `#ffd900`, info/link `#006daa`, body text `#454545` on `#fff`, `--pgn-size-border-radius-base: 0.375rem`, body font `Inter, sans-serif`, button 6px radius/30px height/14px weight 500, card radius 8px with `0 0 0 1px rgba(0,0,0,.15)`. These are this Indigo install's values, not Paragon defaults.
- Patterns **[O]**: white header with 1px shadow, text nav links, user dropdown right; learning MFE has a two-line course title, underline tabs "Course / Progress / Dates", a light-tinted "Pick up where you left off" banner with a primary button, sequence rows with check icons, a "Course Tools" link list; footer "Powered by Tutor / Open edX".
- Visible sizes **[O]**: page title 24px/700, course name 18px/700, section heading 20px/700, body/links 16px, buttons and tabs 14px/500, meta 12px.

### 4.2 Moodle 4.x (resolved from primary sources; see Appendix B)
- Design system: `moodlehq/design-system` builds tokens with Style Dictionary into `tokens/css|scss|dtcg` **[V]**; Moodle core imports them as `$mds-*` in `public/theme/boost/scss/preset/default.scss` **[V]**. design.moodle.com itself is a JS app and was not readable **[U]**.
- Colours **[V]** (`tokens/css/light.css`): `--mds-color-blue-500: #0f6cbf`, blue-600 `#0c5699`, blue-700 `#094173`, blue-50 `#e7f0f9`; green-500 `#357a32`, red-500 `#ca3120`, yellow-500 `#f0ad4e` (yellow-600 `#c08a3e`), cyan-500 `#008196`; gray-100 `#f8f9fa`, gray-200 `#e9ecef`, gray-300 `#dee2e6`, gray-500 `#8f959e`, gray-600 `#6a737b`, gray-700 `#495057`, gray-900 `#1d2125`. Interactive primary default = blue-500, hover = blue-600, active = blue-700 **[V]**.
- Boost preset **[V]** (`default.scss`): `$primary: $blue` (= blue-500), `$border-radius: .5rem`, `$border-radius-lg: .6rem`, `$body-bg: $gray-100` (`#f8f9fa`), `$card-bg` white, `$card-border-color` gray-200, `$input-border-color` gray-500, `$link-decoration: none` with underline on hover.
- Typeface **[V]**: `$font-family-sans-serif` is `$mds-font-family-base` (`--mds-typography-font-family-sans-serif: Noto Sans`) with fallback `system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", "Liberation Sans", Arial, sans-serif`; Noto Sans is shipped in `theme/boost/fonts/noto-sans/` (`fonts.scss`). Heading line heights `h1 3rem ... h6 1.2rem`, paragraph `1.5rem` **[V]**. Base font size and exact heading sizes were **not read [U]**.
- Bootstrap 5 migration: the 4.5 dev notes say a "bridge" replaces Bootstrap 4 features dropped in Bootstrap 5 and icons moved to Font Awesome 6 **[V moodledev.io 4.5]**.
- Navigation **[V, via official docs summaries; the dev wiki page returned 403 and was not read in full]**: Moodle 4.0 moved primary navigation to a horizontal bar, with a secondary menu under it (course tabs such as Course, Participants, Grades), a tertiary tier for context options, a left **Course index** drawer in courses, and blocks moved to a closable right-hand drawer; on mobile the primary navigation becomes a drawer. Exact current labels **[U]**.
- Header colour/navbar styling **[U]** (not read).

### 4.3 Canvas (Instructure UI)
- `@instructure/ui` 11.7.10, **MIT**, peer deps `react >=18 <=19` **[V npm]**; maintained (published 2026-11-02) **[V]**.
- Canvas theme (`packages/ui-themes/src/themes/canvas`) **[V]**: `ic-brand-primary` = `blue4570` = `#2B7ABC`; `ic-link-color` = `blue5782` = `#0E68B3`; `ic-link-decoration: none`. Palette primitives **[V]**: grey11 `#F2F4F4`, grey14 `#D7DADE`, grey24 `#9EA6AD`, grey30 `#8D959F`, grey45 `#6A7883`, grey57 `#586874`, grey100 `#334451`, grey125 `#273540`, blue12 `#E0EBF5`, blue45 `#2B7ABC`, blue57 `#0E68B3`, green45 `#03893D`, green57 `#027634`, orange45 `#CF4A00`, orange57 `#B34000`, red45 `#E62429`, red57 `#C71F23`.
- Typeface **[V]**: `fontFamily: LatoWeb, Lato, "Helvetica Neue", Helvetica, Arial, sans-serif`. Scale **[V]**: content/label 1rem (16px), contentSmall 0.875rem, legend 0.75rem, titleCardRegular 1.25rem, titleModule 1.5rem, titleSection 1.75rem, titlePageMobile 2rem, titlePageDesktop 2.25rem; weights 400/700; line height 1.5.
- Radii **[V]**: radiusSmall 2px, radiusMedium 4px, radiusLarge 8px. Which radius the Canvas product uses for buttons/cards **[U]**.
- Navigation **[V via university/Instructure guide summaries; official pages not opened]**: global navigation left rail (Account, Dashboard, Courses, Calendar, Inbox, Help...) plus a course navigation menu to its right whose links are chosen per course by the instructor; on mobile web the global menu collapses behind a button; in the Canvas Student app the global navigation sits at the bottom. Canvas product header/rail colours and default page background **[U]** (the rail colour is customised per institution).
- Not adopted as components; used for token values only.

### 4.4 Common ground across the three LMSs (what the neutral base copies)

| Aspect | Open edX (Indigo) | Moodle 4.x | Canvas | Engage neutral decision |
|---|---|---|---|---|
| Brand family | Navy `#15376d` [O] | Blue `#0f6cbf` [V] | Blue `#2b7abc` [V] | Mid blue `#1D5FA6`, 6.48:1 on white |
| Primary button | filled brand, white text [O] | filled blue, white [V] | filled blue [V] | Filled primary, white text, one per view |
| Secondary button | outline [O] | outline variants [V] | outline (InstUI, [U]) | Outline in primary colour |
| Card radius | 8px [O] | `.5rem` = 8px [V] | `radiusLarge` 8px [V] | 8px |
| Control radius | 6px [O] | 8px [V] | 4px (`radiusMedium`) [V, assignment U] | 8px (presets may set 4-8) |
| Body font | Inter [O] | Noto Sans [V] | Lato [V] | Inter + system fallback (the system stack Moodle itself falls back to [V]) |
| Body size | 16px [O] | 16px [U: base size not read; paragraph line height 1.5rem is V] | 16px content [V] | 16px / 24px |
| Page background | white [O] | `#f8f9fa` [V] | [U] | White with `#F4F6F8` bands |
| Links | no underline in nav | no underline, underline on hover [V] | no underline [V] | Underlined in running text (WCAG 1.4.1), plain in nav |
| Navigation | Top bar + underline course tabs [O] | Top bar + secondary tabs + course index drawer [V] | Left rail + course menu [V] | One top bar + three labelled underline tabs, two levels deep |
| Feedback | tinted alerts with icon [O] | tinted alerts (Bootstrap) [V] | tinted alerts (InstUI) [U] | Tinted `Alert` with icon + text |
| Dark mode | optional toggle [V] | `colour-mode.scss` / `dark.scss` exist [V] | [U] | Follow OS only (O5) |

Best patterns taken from each (kept small, none requires a new feature):
- **Open edX**: underline tabs; a tinted "next step" banner with one button (used for the student's next event, section 9).
- **Moodle**: breadcrumb trail and a secondary tab row for a page's sections (club Overview / Events / Members); comfortable 8px radii and `#f8f9fa`-style subtle page bands.
- **Canvas**: very plain 16px/700 hierarchy, dates grouped and visible, a clear mobile bottom-reach navigation habit (Engage keeps top tabs on mobile but sizes them for thumbs). Canvas "To-do/Coming up" style summary **[U]** is the model for the "Next up" strip.

### 4.5 LTI tools in an LMS
Deep Linking validation requires `window` among accepted presentation targets (`service/src/engage/lti/services.py:901-905`) and `document_target` defaults to `window` (`lti/models.py:233`) **[V in repo]**. That LTI 1.3 launches can request `window`/`iframe`/`embed` via `launch_presentation` is general 1EdTech knowledge **[U: not fetched]**. Whether any LMS passes theme/brand data in a launch is **[U]**; assume none and use explicit configuration (section 5.4).

### 4.6 Accessibility baseline (WCAG 2.2) **[V w3.org/TR/WCAG22]**
AA criteria used: 1.4.3 contrast (4.5:1 text, 3:1 large), 1.4.1 use of colour, 1.4.11 non-text contrast 3:1, 2.4.7/2.4.11 focus visible and not obscured, 2.5.7 dragging alternatives, 2.5.8 target size minimum 24x24, 3.3.8 accessible authentication (relevant to the check-in code: allow paste and typing). 2.3.3 is AAA; honoured anyway via reduced motion.

### 4.7 Existing project lens: impeccable
`skills/impeccable/SKILL.md` Operate mode for app UI ("scanability, consistency, native expectations outrank expression"); `reference/craft-floor.md` bans eyebrow/kicker labels, same-size icon+heading+text cards as page structure, ghost cards (border under soft shadow), glass/blur as decoration, hover-driven decoration, pills for non-small controls, nested cards, and a modal for a task that needs neither interruption nor protected focus. Engage violates several (section 6). Conflict to resolve: craft-floor calls the platform sans a failure for *own-world* pages and says card radii stay 12-16px; "the brief wins", and this brief pins Inter/system sans and 8px radii because the product is an LMS companion. Record both in `DESIGN.md`.

---

## 5. Theming architecture

### 5.1 Decision: Tailwind v4 + CSS-variable tokens (no LMS component library)

| Criterion | Tailwind + tokens (recommended) | Adopt `@openedx/paragon` (or another LMS library) |
|---|---|---|
| React 19 | Works (current stack) | Paragon peer range stops at React 18 [V] |
| Bundle size | Tokens are a few KB of CSS | Pulls Bootstrap 4, react-bootstrap 1.x, FontAwesome, react-table 7 [V] |
| LMS neutrality | Neutral by construction | Each library is one LMS's look |
| Fluid/Apple feel | Full control (motion on every control) | CSS-transition based; retrofitting springs is awkward |
| Licence | Own code, AGPL-3.0-or-later (`LICENSE` [V]) | Paragon Apache-2.0 [V]; InstUI MIT [V]; Moodle design-system licence **[U]** |
| Preset cost | Swap a short CSS block | n/a |

Instructure UI (MIT, React 18-19 [V]) remains a possible later option but is not worth adding.

### 5.2 Token layers (defined once in `frontend/src/index.css`, Tailwind v4 `@theme`)
Names are neutral. **No `--pgn-*`, `--mds-*` or `--ic-*` names anywhere in Engage.**

1. **Semantic colour tokens** (what components use, exposed as Tailwind utilities `bg-surface`, `text-muted`, `border-control`, `bg-primary`, ...):
   `--color-surface` (page), `--color-surface-raised` (cards, menus, dialogs), `--color-surface-subtle` (bands, table headers), `--color-surface-tint` (selected row, banner), `--color-text`, `--color-text-muted`, `--color-border` (decorative), `--color-border-control` (inputs, 3:1), `--color-primary`, `--color-primary-hover`, `--color-primary-active`, `--color-on-primary`, `--color-link`, `--color-success` / `--color-success-bg` / `--color-success-text`, same trio for `danger`, `warning`, `info`, `--color-neutral-bg` / `--color-neutral-text` (neutral badge), `--color-focus`, `--color-scrim`.
2. **Shape and layout tokens**: `--radius-control`, `--radius-card`, `--radius-badge`, `--control-height`, `--control-height-touch`, `--row-height` (set by density), `--space-1..7`, `--shadow-1/2/3`, `--header-bg`, `--header-fg`, `--header-border`.
3. **Type tokens**: `--font-sans`, `--text-title`, `--text-heading`, `--text-subheading`, `--text-body`, `--text-small`, `--text-caption` (each with a line-height pair).
4. **Preset blocks** (`frontend/src/themes/{neutral,openedx,moodle,canvas}.css`), selected by `data-theme` on `<html>`; they redefine only the whitelist in section 5.3.
5. **Density**: `[data-density="compact"]` on an officer/staff container sets `--row-height: 44px` and tighter spacing; default (comfortable) is student density.

No component may use `stone-*`/`amber-*`/hex (today 1010 `stone-*` occurrences [V grep]). Aim for zero `dark:` variants in components: dark mode is a token swap (section 5.5).

### 5.3 Presets: mechanism and whitelist
`<html data-theme="neutral|openedx|moodle|canvas">`. Neutral is defined on `:root` as the full token set. A preset block `[data-theme="openedx"] { ... }` may redefine **only**:

| Token group | Tokens a preset may set |
|---|---|
| Brand | `--color-primary`, `--color-primary-hover`, `--color-link`, `--color-surface-tint` |
| Type | `--font-sans` (and its `@font-face`) |
| Shape | `--radius-control`, `--radius-card` |
| Header (optional) | `--header-bg`, `--header-fg`, `--header-border` |
| Page band (optional) | `--color-surface` only when the LMS page colour differs (Moodle `#F8F9FA`) |

Everything else (status colours, text, control borders, focus ring, spacing, motion, density, component structure, copy) is **shared and not overridable** by presets. This keeps the Open edX, Moodle and Canvas versions of every screen identical in structure and guarantees one accessibility audit.

Precedence (lowest to highest): neutral `:root` defaults, preset block, **institution override** (inline custom properties on `<html>` written by `lib/theme.ts` from runtime config). The institution override sets `--color-primary`, derives `-hover` (OKLCH, about 20% darker), `--color-link`, `--color-surface-tint`, and picks `--color-on-primary` (white or near-black, whichever passes 4.5:1). `--color-primary-active` is always `color-mix(in oklab, var(--color-primary-hover), black 15%)`. If the institution colour cannot reach 4.5:1 for link text on white after adjustment, `lib/theme.ts` darkens `--color-link` and logs a warning. Institution logo and name replace the brand mark in the header (not a token).

Preset selection: explicit setting if present, else **by connector kind** (`openedx` to `openedx`, `moodle` to `moodle`, `canvas` to `canvas`, anything else or unknown to `neutral`). The theme id is resolved server-side and inlined in the SPA HTML (`data-theme`) so there is no flash of the wrong theme.

### 5.4 Configuration (Tutor plugin, env, service)
Today `tutor-contrib-engage` defines no branding settings (`CONFIG_DEFAULTS` in `tutor-plugin/tutorengage/plugin.py:19-35` hold host, DB, LTI, connector settings only [V]; `ENGAGE_CONNECTOR_KIND` defaults to `openedx`). New settings, **none Indigo-specific**:

| Tutor setting | Default | Meaning |
|---|---|---|
| `ENGAGE_THEME_PRESET` | `""` | `""` derives from `ENGAGE_CONNECTOR_KIND`; or `neutral`, `openedx`, `moodle`, `canvas` |
| `ENGAGE_BRAND_PRIMARY_COLOR` | `""` | `#RRGGBB`; empty keeps the preset's primary. Documented tip: "Open edX operators can set this to their `INDIGO_PRIMARY_COLOR`". Do not default it to `{{ INDIGO_PRIMARY_COLOR }}` (breaks when Indigo is absent **[U]**) |
| `ENGAGE_BRAND_LOGO_URL` | `""` | `https` or same-origin URL; empty shows the "Engage" wordmark |
| `ENGAGE_BRAND_NAME` | `"Engage"` | Header brand text and logo `alt` |

Mapped to service env vars `ENGAGE_THEME_PRESET`, `ENGAGE_BRAND_PRIMARY_COLOR`, `ENGAGE_BRAND_LOGO_URL`, `ENGAGE_BRAND_NAME` (validated at startup: hex regex, URL scheme; invalid values are ignored with a logged warning). The service exposes a tiny public, cacheable `GET /api/theme/` returning `{preset, primary, logoUrl, name}`, and inlines the same values in the SPA HTML template (`service/src/engage/spa`). The old proposal's `ENGAGE_ENABLE_DARK_TOGGLE` and `ENGAGE_THEME=openedx|moodle|canvas` names are dropped (O5; `neutral` added).

Why not inherit from the LMS: Engage runs on its own origin (`ENGAGE_HOST`), so it cannot read LMS CSS variables; `INDIGO_PRIMARY_COLOR` affects LMS/CMS only, not MFEs [V]; whether any LMS passes theme data in an LTI launch is **[U]**. Do not rely on it. Check the app's CSP/`img-src` before enabling external logo URLs **[U]**.

### 5.5 Light/dark
Follow the OS only (O5): neutral tokens define a light set on `:root` and a dark set under `@media (prefers-color-scheme: dark)`. No toggle, no `localStorage`, no `data-color-scheme`. Presets and the institution override define **light values only**; in dark, `lib/theme.ts` lifts the active primary and link to at least 4.5:1 on the dark surface (OKLCH lightness ladder) and picks `--color-on-primary` accordingly. LMS dark values for Open edX (Indigo toggle click failed in the audit), Moodle and Canvas were **not verified [U]**; the dark palette in 7.2 is Engage's own and provisional.

---

## 6. Diagnosis: top problems with evidence

| # | Problem | Evidence (screenshot / code) |
|---|---|---|
| 1 | Brand-less warm-grey "stone" palette; primary is near-black, so no institutional colour and no obvious primary action | `eng-clubs-d.png`; `Button.tsx:42-47`; 1010 `stone-*` uses |
| 2 | Pill-tab tray navigation with icons, and pill category chips; mobile nav is icon-only with no visible labels (names exist only as `aria-label`) | `Header.tsx:92`; `ClubDirectory.tsx:98-107`; `eng-clubs-d.png`, `eng-clubs-m.png` |
| 3 | Oversized radii and ghost cards (border + soft shadow) as the universal container | 54x `rounded-2xl`, 16x `rounded-3xl`; `eng-club-d.png`, `eng-me-d.png` |
| 4 | Brand icon in rounded square + "Student Life"; login is a floating card with shadow and shield icon | `Header.tsx:17,68,76`; `eng-login-d.png` |
| 5 | Marketing/AI-flavoured and jargon copy ("Discover Campus Clubs", "Official Pass", "Verified Attendance Ledger", "Protected by ... PKCE OAuth2") | `ClubDirectory.tsx:74-77`; `MyInvolvementView.tsx:175`; `eng-login-d.png`; `eng-me-d.png` |
| 6 | Dark "ID card" hero with big numbers and "OFFICIAL PASS" label | `eng-me-d.png`; craft-floor bans the hero-metric template |
| 7 | Uppercase tracked section labels (eyebrows) | `eng-club-d.png`; 15 `uppercase` and 15 `tracking-wide(r/st)` occurrences [V grep] |
| 8 | Glass/blur, lift and stagger as decoration | `Header.tsx:62`, `Modal.tsx:139`, `UserMenu.tsx:169`, `ManageMenu.tsx:173`, `DeepLinkPicker.tsx:346`; `cardHover` x4; `staggerItem` on directory; dead `.glass-*` CSS |
| 9 | Sparse card grids waste the page when there are 1-2 items; roster/attendance are cards/modals; empty states are dashed boxes with an icon tile | `eng-clubs-d.png`, `eng-me-d.png`, `OfficerRosterModal.tsx` (352 lines in a modal) |
| 10 | Visual-layer accessibility: input fill `stone-100` on `stone-50` page has ~1.04:1 boundary and border is transparent until focus (`Input.tsx:26`); placeholder `stone-400` on `stone-100` about 2.3:1 | `eng-newevent-d.png`; computed with the Node WCAG formula |
| 11 | No course context beyond an amber pill on `md+`, hidden on mobile; no breadcrumb or "Back to course" | `Header.tsx:84`; `eng-clubs-m.png` |
| 12 | Check-in on a phone is the headline use case, but the dialog has heavy blur, a key-icon tile, six `div` digit boxes (not an input, so no SMS autofill/paste), and a phone-style keypad shown on desktop where a keyboard is faster | `CheckInModal.tsx:139-167`; `eng-checkin-d.png` |

Positive: strong keyboard/focus handling, reduced motion via `MotionConfig` (`App.tsx:87`), skeletons exist, axe e2e exists.

Event screens (captured on a second pass; event cards are buttons, not links; the live stack has one event, "Robot Build Night", under My RSVPs): `eng-events-rsvps-d.png`, `eng-event-d.png`, `eng-checkin-d.png`, `eng-roster-d.png`. The officer panel is an amber box with an uppercase tracked heading and a monospace PIN; event detail is one large `rounded-3xl` ghost card with an icon tile per fact.

---

## 7. Concrete tokens

All ratios computed with the WCAG relative-luminance formula (Node/Python script, 2026-11-03). Re-implement as a unit test over the token files in Phase 1 so ratios are enforced in CI, for neutral **and every preset** (preset primary/hover/link/tint against white, surface-subtle and on-primary).

### 7.1 Neutral default, light
| Token | Hex | Contrast |
|---|---|---|
| `--color-surface` | `#FFFFFF` | n/a |
| `--color-surface-raised` | `#FFFFFF` (distinguished by border/shadow) | n/a |
| `--color-surface-subtle` | `#F4F6F8` | `--color-text` on it 15.29; muted 5.64 |
| `--color-surface-tint` | `#EAF2FB` | primary on it 5.74 |
| `--color-text` | `#1B1F24` | 16.56 on white |
| `--color-text-muted` | `#59636E` | 6.11 on white, 5.64 on subtle |
| `--color-border` (decorative) | `#D5DAE0` | decorative only; never the sole control boundary |
| `--color-border-control` | `#737B85` | 4.28 on white, 3.96 on subtle (needs 3:1) |
| `--color-primary` / `-hover` / `-active` | `#1D5FA6` / `#164A84` / derived | 6.48 / 8.95 on white |
| `--color-on-primary` | `#FFFFFF` | 6.48 on primary |
| `--color-link` | `#0B5CAD` | 6.67 on white, 6.16 on subtle |
| `--color-success` (icon/fill) | `#178253` | 4.82 on white |
| success text / bg | `#0F6B43` on `#E6F4EC` | 5.78 |
| `--color-danger` (fill) / text on bg | `#B3261E` / `#A8222E` on `#FBEAEC` | 6.54 on white / 6.16 |
| warning text / bg | `#7A4F00` on `#FFF4D6` | 6.51 (never use a yellow as text) |
| info text / bg | `#0B5CAD` on `#E8F1FA` | 5.84 |
| neutral badge text / bg | `#3F4750` on `#EEF1F4` | 8.31 |
| `--color-focus` | 2px `#1D5FA6` ring + 2px offset in surface colour (dual) | 6.48 on white, 5.74 on tint |
| `--color-scrim` | `rgba(0,0,0,.5)` | n/a |

### 7.2 Neutral default, dark (follows OS; provisional [U], Engage's own, not an LMS match)
Surface `#1C2026`, raised `#242A31`, subtle `#262C33`, text `#E8EAED` (13.57), muted `#A9B1BA` (7.54), control border `#7C8691` (4.42), primary `#7FB0EC` (7.26; on-primary `#0A1E38`, 7.43), link `#8CBCF0` (8.23), success `#4CC38A` (7.38), danger `#FF8A94` (7.25), warning `#F2C14E` (9.75). Contrast checked on the surface value; raised/subtle values must be re-checked in the Phase 1 test.

### 7.3 Type (neutral)
Font: **Inter** (variable, self-hosted, `font-display: swap`) then `system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans", Arial, sans-serif` (the same fallback chain Moodle uses [V]). Licence of Inter (SIL OFL) to confirm **[U]**.

| Token | Size / line | Weight | Use |
|---|---|---|---|
| `--text-title` | 24/32 (mobile 22/28) | 700 | page H1 |
| `--text-heading` | 20/28 | 600 | section H2 |
| `--text-subheading` | 16/24 | 600 | list titles, H3 |
| `--text-body` | 16/24 | 400 | everything readable (raised from 14px for phones) |
| `--text-small` | 14/20 | 400 | meta lines, helper text, badges |
| `--text-caption` | 12/16 | 400 | timestamps only; never required information or actions |

Tabular figures for times, counts, codes. Prose measure max 70ch. No uppercase tracked labels; section labels are normal case 600. Buttons and tabs 16px/600 on touch, 14-16px/600 on desktop. Anything a student must read or tap is at least 14px.

### 7.4 Shape, spacing, elevation, motion (neutral)
| Token | Value | Basis |
|---|---|---|
| Space scale | 4, 8, 12, 16, 24, 32, 48; gutter 16 mobile / 24 desktop | common |
| `--radius-control` | 8px | Moodle `.5rem` [V], Open edX 6 [O], Canvas 4 [V] |
| `--radius-card` | 8px | Open edX 8 [O], Moodle 8 [V], Canvas large 8 [V] |
| `--radius-badge` | 4px | Canvas medium [V] |
| Elevation | `--shadow-1` `0 1px 2px rgba(0,0,0,.08)` (cards, if no border), `--shadow-2` `0 4px 12px rgba(0,0,0,.15)` (menus), `--shadow-3` dialogs; **border or shadow per surface, never both** (floating layers may use both) | craft-floor |
| `--control-height` | 40px; `--control-height-touch` 44px (applied under `@media (pointer: coarse)` and always for primary actions) | WCAG 2.5.8 min 24; 44 is Apple/WCAG 2.5.5 AAA |
| `--row-height` | 56px comfortable (students), 44px compact (officers) | section 3.2 |
| Motion | press 80ms ease-out; hover colour 120ms; menus/popovers spring (0.35s, zeta 1); dialog/sheet spring 0.38s; page change none or 150ms crossfade | section 8 |
| Breakpoints | 375 base, 768, 1024; content max-width 1120 | mobile first |

### 7.5 Preset table (thin: only these values differ)
| Token | `neutral` | `openedx` | `moodle` | `canvas` |
|---|---|---|---|---|
| `--color-primary` | `#1D5FA6` | `#15376D` [O] | `#0F6CBF` [V mds blue-500] | `#2B7ABC` [V `ic-brand-primary`] |
| `--color-primary-hover` | `#164A84` | `#112C57` [O] | `#0C5699` [V blue-600] | `#0E68B3` [V blue5782] |
| `--color-link` | `#0B5CAD` | `#006DAA` [O] (5.57) | `#0F6CBF` (5.36) [U: Moodle link colour not read; proposed] | `#0E68B3` [V `ic-link-color`] (5.75) |
| `--color-surface-tint` | `#EAF2FB` | `#F2F7F7` [U: banner hex not sampled] | `#E7F0F9` [V blue-50] | `#E0EBF5` [V blue12] |
| `--font-sans` | Inter | Inter [O] | Noto Sans [V] then system fallback | Lato (LatoWeb) [V] then Helvetica Neue/Arial |
| `--radius-control` | 8px | 6px [O] | 8px [V] | 4px [V radiusMedium; component assignment U] |
| `--radius-card` | 8px | 8px [O] | 8px [V] | 8px [V radiusLarge] |
| `--color-surface` (page) | `#FFFFFF` | `#FFFFFF` [O] | `#F8F9FA` [V body-bg] | `#FFFFFF` [U] |
| Header | white, 1px border | white, 1px shadow [O] | white, 1px border [U] | white, 1px border [U] (Canvas rail colour is institution-specific; a dark option is out of scope) |

Contrast checks: primary on white and white on primary - `#15376D` 11.67, `#0F6CBF` 5.36, `#2B7ABC` 4.55 (barely passes 4.5:1; the institution guard must not lighten it), `#1D5FA6` 6.48. Preset font files (Inter, Noto Sans, Lato; all assumed SIL OFL **[U: confirm Lato and Noto licences before shipping]**) are declared in the preset CSS with `@font-face`, so a browser downloads only the face the active preset uses. Moodle ships Noto Sans itself [V], which supports self-hosting.

Category badges: one neutral badge (`--color-neutral-bg`, `--color-neutral-text`, 1px border); category conveyed by text. Colour is reserved for status (section 3.2 rule 2).

---

## 8. Motion: what to remove, keep, and retune

Spring arithmetic (response T = 2*pi/sqrt(k/m), damping ratio zeta = c/(2*sqrt(k*m))), computed 2026-11-03 **[V]**:

| Config (`frontend/src/lib/motion.ts`) | k / c / m | zeta | T (s) | vs AGENTS.md mandate (zeta 1.0, 0.35-0.40s) |
|---|---|---|---|---|
| `fluidSpring` | 380 / 38 / 0.9 | 1.03 | 0.306 | too fast (under 0.35) |
| `snappySpring` | 500 / 45 / 0.8 | 1.12 | 0.251 | too fast, over-damped (micro only) |
| `gentleSpring` | 280 / 32 / 1.0 | 0.96 | 0.375 | in range, slightly under-damped |

Proposed: `fluidSpring = { type:"spring", stiffness:273, damping:33, mass:1 }` (zeta 1.00, T 0.38s) and `quickSpring` (stiffness 322, damping 36, mass 1: zeta 1.00, T 0.35s) for menus. Motion's `visualDuration`/`bounce:0` API may express this directly **[U: verify in Motion 12 docs]**.

Remove: stagger/list reveals, `cardHover` lift, hover scale on logos (`ClubCard.tsx:78`), animated backdrop blur, pop-in alert scale. Keep: tap feedback, dialog/menu springs (retuned), skeleton shimmer (static under reduced motion), digit-box pop on keypress. Add: bottom-sheet drag-to-dismiss on mobile (with Close button). Optional shared-element club row to profile transition, only if interruptible (Phase 11).

Reduced motion: `MotionConfig reducedMotion="user"` exists [V `App.tsx:87`] but only disables transform/layout animation, not CSS transitions or opacity; add a global `@media (prefers-reduced-motion: reduce)` rule setting `transition-duration: 0.01ms` and `animation: none` for non-essential animation (spinner replaced by static "Loading" text).

---

## 9. Information architecture and navigation

### 9.1 Changes
- **Header** (one bar): brand (institution logo or "Engage" wordmark), user menu right. No theme toggle (O5).
- **Course context bar** when launched from a course: `Course name (CODE)` and "Back to course" link to the LMS (URL from the launch/`contexts`); mobile: a single truncated line with a back arrow, never hidden. Breadcrumb on detail pages only (`Clubs / Debate Society`).
- **Primary navigation**: three **labelled underline tabs** (Clubs, Events, My activity) directly under the header, identical on every page, scrollable only as a fallback at 320px, 48px tall on touch, no icon-only mode (rule 4).
- **Create/Manage**: staff/officer-only secondary button "Create" with a menu next to the page title where relevant, hidden from students (rule 12).
- **Page header**: title, optional one-line description only if it states a rule, page actions right-aligned; on mobile the primary action drops into a sticky bottom bar (event detail) or the row itself (lists).
- **Renames** (O3): Clubs Directory to **Clubs**, Campus Events to **Events**, My Involvement to **My activity**.

### 9.2 Wireframes (mobile first, then desktop)

Clubs, mobile (375):
```
+---------------------------+
| (logo) Engage    learner1 v|  header
| < ENG101 Demo Course      |  context bar (surface-tint)
| Clubs   Events   My activity|  underline tabs, 48px
|=======                    |
| Clubs                     |
| [ Search clubs          ] |
| [ Filter: All categories v]|
| Robotics Club             |
| Engineering · 2 members   |
| (Member)                  |   status; no primary action
| Debate Society            |
| Academic · 0 members      |
| (Request pending)         |
| Chess Club                |
| Games · 14 members        |
|                  [Join club]|  44px primary
+---------------------------+
```
Rows are 56px+ with the title first, two meta items, a status label and one action (rule 5). Filters live behind one "Filter" button (bottom sheet) on mobile; inline on desktop.

Clubs, desktop (1280): same single column list, max width 1120, rows with trailing action; a `DataTable` is **not** used for students.
```
| Clubs   Events   My activity                          [ Create v ]  | (staff only)
| Clubs                                                               |
| [Search clubs        ]  Category [All v]                            |
| Robotics Club     Engineering · 2 members   (Member)                |
| Debate Society    Academic · 0 members      (Request pending)       |
| Chess Club        Games · 14 members                  [Join club]   |
```

Events, mobile: a **Next up** strip first (only when the student has an upcoming RSVP; uses data already in My RSVPs), then date-grouped rows.
```
| Events                                |
| Next up                               |
| Rover showcase - today 6:00 PM        |
| Quad Lab 101  (You're going) [Check in]|
| [Upcoming] [My RSVPs] [Past]          |  tabs inside page
| Wed 4 November                        |
| Rover showcase        (You're going)  |
| 6:00-8:00 PM · Quad Lab 101           |
| Thu 5 November                        |
| Chess night           12 of 40 going  |
| 7:00 PM · Library                [RSVP]|
```
Desktop: same list, wider, status and action in trailing columns.

Event detail, mobile: title, one fact line each for date/time (with time zone), place, going count, club link; a **sticky bottom bar** holds the single primary action (RSVP / Check in / Cancel RSVP as secondary); details below; officer tools in a collapsed "Officer tools" section visible only to officers.
```
| < Events                              |
| Rover showcase                        |
| Wed 4 Nov, 6:00-8:00 PM (Dubai time)  |
| Quad Lab 101 · 12 of 40 going         |
| Robotics Club                         |
| Details ...                           |
| > Officer tools (officers only)       |
|---------------------------------------|
| [          Check in                 ] |  sticky, safe-area padded
```
Desktop: two columns (details left; action card and, for officers, Officer tools right: PIN with Copy/Rotate, attendance table with CSV download, compact density).

Check-in (all sizes): bottom sheet on mobile, modal on desktop (a short, protected-focus task, so a modal is justified).
```
Check in to Rover showcase
Enter the 6-digit code the event officer shows.
[ _ ][ _ ][ _ ][ _ ][ _ ][ _ ]    one real <input inputmode=numeric autocomplete=one-time-code maxlength=6>
 1 2 3 / 4 5 6 / 7 8 9 / _ 0 <x   keypad on touch only (pointer: coarse), keys 56px
[Cancel]            [Check in]    inline error: "That code isn't right. Check it with the officer and try again."
```
Keep tactile key springs and press feedback (Apple feel); the visible boxes mirror a real input so paste, SMS autofill, screen readers and 3.3.8 work. Success state: "You're checked in." with the event name and a Done button.

Club profile, mobile first: title and logo (48px), `Engineering · 2 members`, one status/primary action ("Join club" / "Request pending" / "Member"), then secondary tabs (Overview, Events, then officer-only Members and Requests). Officer actions (Edit, Archive, Approve/Decline) sit inside officer-only tabs and a single "Manage" menu. Removes the 256px black hero banner and floating avatar.

My activity: remove the dark pass card.
```
My activity
1 club · 1 RSVP · 0 attended          plain text row
Next up      (same strip as Events)
Clubs        list: Club, role
Events       list: attended, with date
Course spaces list or "You are not in any course spaces yet. They appear after your LMS enrolment syncs."
Calendar     [Subscribe to calendar]
Privacy      switch "Include me in course recommendations", disclosure "What Engage stores"
```
Manage forms (new club/event): single column, max 640px, labels above, helper text below, required marker, fieldsets ("Basics", "Schedule", "Capacity"), sticky footer with Cancel (secondary) and primary action; time zone line kept; label text unchanged for e2e.

Login: plain centred panel on `--color-surface-subtle`, institution logo/name, one primary button "Sign in with Open edX" (platform name from the connector/preset), one helper line. Remove "Protected by ... PKCE OAuth2". Dev persona switcher clearly labelled "Development only".

---

## 10. Component-by-component spec

| Component | Before (file) | After | Key rules |
|---|---|---|---|
| Button | `common/Button.tsx` black primary, `rounded-xl`, 5 variants | Primary `--color-primary`, secondary outline in primary, tertiary text, danger; `--radius-control`; 40px (44 on touch and always for primary actions); loading keeps width; keep `whileTap` 0.97 | One filled primary per region (rule 1); dual focus ring; disabled uses reduced contrast **plus** visible reason text (not only a tooltip); icon-only gets `aria-label` and 44x44 on touch |
| Input / Select / Textarea / FormField | `Input.tsx` grey fill, transparent border | White fill, 1px `--color-border-control`, `--radius-control`, focus ring; label above (16/600), helper (14 muted), error text + icon + `aria-describedby`; native `<select>` | Required marker; error summary at form top on submit; 16px font; keep user input on error |
| Search | `SearchInput` | Input with leading icon, clear button 44px on touch (24 min) | `role="search"` |
| StatusBadge (new) / Badge | `common/Badge.tsx` 14 hue variants, pills | `StatusBadge` implements the table in 3.2 rule 2 (text + icon + semantic tint, `--radius-badge`); `Badge` stays for neutral labels. Category variants map to neutral | Keep `BadgeVariant` names to avoid churn; status never colour-only |
| Tabs | pill tray in `Header.tsx`, `EventsFeed.tsx` | `Tabs` (underline, 2px primary active, `<nav>` links for page nav, `role=tablist` for in-page); roving tabindex; sliding underline uses a spring | Labels visible at all widths; 48px touch height |
| Card | ad hoc `rounded-2xl border shadow` | Only for self-contained objects (a course space panel, a form section). `--radius-card`, border **or** shadow; never nested | Prefer lists |
| ListRow (primary student list) | `ClubCard`, `EventCard`, memberships | `ListRow`: title link (16/600), up to two meta items, `StatusBadge`, one trailing action; full-row hit area (stretched link, `ClubCard.tsx:102-109`); 56px min | Press feedback 0.98 on touch only; no multi-column grids on mobile |
| DataTable (officer/dense) | none (cards/modals) | Sticky header on `--color-surface-subtle`, `--row-height` 44 compact, sort buttons with `aria-sort`, tabular right-aligned numerics, mobile degrades to ListRow-style stacked rows; caption or `aria-label` | Used for roster, attendance, memberships; **not** the default for student lists |
| Alert | ad hoc red/green boxes | `Alert` (info/success/warning/danger): tinted bg, 1px border, icon + title + body + optional action; `role="alert"` for errors only | Contrast per 7.1 |
| Toast | none | Optional, 5s, pausable, `role="status"`, Close button | Not for errors needing action |
| Modal / Sheet | `Modal.tsx` blur + `rounded-2xl` | Solid scrim, `--radius-card`, title + Close (44px on touch), footer actions right-aligned (primary right); spring y/opacity; bottom sheet under 640px with drag handle + Close; focus trap kept | Escape, focus restore, `aria-labelledby` via `useId` (fix `modal-title` collision) |
| EmptyState | `EmptyState.tsx` dashed box, icon tile | Plain block: 16/600 title, one sentence on why and what to do, one primary/secondary action when the student can act; inline variant ("No attendees yet") | Rule 8; no tile, no dashed border |
| ErrorState | `ErrorBoundary`, `NotFound`, `Forbidden`, inline fetch errors | `Alert`-style panels: plain cause, what to do, Retry/Back link; no centred hero icons | Rule 9 |
| Loading | `Skeleton.tsx` | Skeletons shaped like final rows; static in reduced motion | `aria-busy` on region |
| StickyActionBar (new) | none | Mobile bottom bar holding the one primary action; safe-area padding; `scroll-padding-bottom` equal to its height | Rule 7; hidden at `md+` where the action sits in the page |
| Check-in keypad | `CheckInModal.tsx` | As in section 9.2 | Real input; paste works; keypad `pointer: coarse` only |
| Manage menu / User menu | `ManageMenu.tsx`, `UserMenu.tsx` | Solid dropdown, `--radius-card`, 44px items on touch, dividers; user menu shows name, email, role as text; items: Log out | Arrow keys, Esc, focus return; no theme item (O5) |
| Brand mark | `AcademicCrest` in `Header.tsx` | Institution logo (config) or "Engage" wordmark; no shield icon, no "Student Life" | Logo `alt` = brand name |
| Footer | none | Minimal: "Engage" version/help link; optional | n/a |

---

## 11. Copy and tone

Principles: plain words, verbs for actions, state what happened and what to do next, no superlatives, no "campus guilds", no "official", no security jargon, sentence case, dates `Wed 4 Nov 2026, 6:00-8:00 PM GST`, "you/your" addressed to the student.

| Current string (file) | Proposed |
|---|---|
| "Discover Campus Clubs" (`ClubDirectory.tsx:77`) | "Clubs" |
| "Explore active student organizations, engineering teams, and campus guilds." | (remove) or "Join a club to see its events and check in." only if useful |
| "Search clubs, tags, or topics..." | "Search clubs" |
| "All Clubs" chip | Category select with "All categories" |
| "Failed to load student clubs" | "Clubs could not be loaded. Check your connection and try again." + Retry |
| "Campus Events & Activities" / "Join workshops, guest lectures, hackathons..." | "Events" |
| "No upcoming events scheduled / Check back later..." | "No upcoming events. Events from your clubs appear here once they are published." |
| "My Campus Involvement" / "Your official record of student organization memberships and verified event attendances." | "My activity" / "Clubs you belong to and events you attended." |
| "Official Pass", "Verified Attendance Ledger" | "Summary", "Attendance" |
| "No verified attendances yet / Attend campus events and check in with the 6-digit PIN..." | "No attendance recorded. Check in at an event with the code the officer shows." |
| "Engage Campus Life / Sign in with your campus credentials..." | "Sign in to Engage" / "Use your Open edX account." (platform name from the preset/connector) |
| "Protected by university single sign-on & PKCE OAuth2 authentication." | (remove) |
| "Log in with Open edX" | "Sign in with Open edX" (**e2e matches `/Log in with Campus edX/i`; change tests with the string**) |
| "Back to Directory" | breadcrumb "Clubs" |
| "Verifying check-in..." | "Checking in..." |
| "Successfully checked in! Attendance recorded." | "You're checked in." (e2e asserts old text) |
| "Invalid check-in PIN." | "That code isn't right. Check it with the event officer and try again." (e2e asserts old text) |
| "Archive Club" | "Archive club"; confirm dialog states the consequence |
| "Join Club" / "RSVP to Attend" | "Join club" / "RSVP" |

---

## 12. Accessibility plan (WCAG 2.2 AA)

- **Contrast**: every pair in section 7 computed; a token unit test fails CI under 4.5:1 (text) / 3:1 (UI) for neutral and all presets. Placeholder uses `--color-text-muted` (replaces `placeholder:text-stone-400`).
- **Colour not sole signal** (1.4.1): status badges carry text and icon; links in running text are underlined; category badges are neutral text.
- **Control boundaries** (1.4.11): input border `--color-border-control`, never transparent.
- **Focus** (2.4.7, 2.4.11): one global dual `:focus-visible` ring; sticky header and bottom bar must not hide focused elements (`scroll-padding-top`/`-bottom`, tested in e2e with a keyboard tab sweep). Replace the underline-only focus in `ClubCard.tsx:106`.
- **Target size** (2.5.8): minimum 24x24, design 44 for student controls; modal Close (`p-1.5` + 16px icon = 28px) becomes 44px on touch.
- **Dragging** (2.5.7): bottom-sheet drag is always paired with a Close button.
- **Authentication** (3.3.8): check-in code accepts paste and `autocomplete="one-time-code"`.
- **Keyboard**: tabs roving tabindex, menus arrow keys, modal trap (exists), table sort via buttons.
- **Semantics**: labelled nav landmarks, ordered headings, `aria-current="page"` on tabs, live region for RSVP/check-in results, `lang`, unique ids via `useId` (`Modal.tsx` hardcodes `modal-title`).
- **Motion**: reduced-motion rules (section 8).
- **Responsive/zoom**: 320px reflow, 200% zoom, text-only resize; no horizontal scroll except labelled data-table regions.
- **Testing**: keep `@axe-core/playwright` (e2e/ui-flows) and extend to every screen in light and dark, once per preset in the preset phase, plus a manual screen-reader pass (VoiceOver, NVDA) per phase.

---

## 13. AGENTS.md change (keep both requirements)

Replace the current bullet "4. Apple Fluid Interface & Impeccable UI Craft" with:

```md
4. **Neutral, student-first look + Apple Fluid feel** (two independent requirements; both are mandatory):
   - **Look (visual language)**: Engage is an LMS-agnostic companion launched from Open edX, Moodle
     and Canvas. The default look is a neutral token theme; each LMS is only a thin preset
     (`data-theme` = `neutral|openedx|moodle|canvas`: brand colour, font, radius, optional header).
     The institution's logo and colour override any preset.
     - Use only semantic design tokens (`bg-surface`, `text-muted`, `bg-primary`, `rounded-control`,
       ...); never raw palette classes (`stone-*`, `amber-*`), hex values, or LMS-named tokens
       (`--pgn-*`) in components. Presets may only change the whitelist in `docs/UI_REVAMP_PLAN.md`.
     - Students and learners are the primary users. Mobile first (375px), 16px body text, one obvious
       primary action per view, visible status text (not colour alone), plain language, a shallow
       three-tab navigation, scannable lists, 44px touch targets, helpful empty states and errors.
       Officer/staff tools are denser (`data-density="compact"`) but never displace the student UI.
     - Flat and calm: 4-8px radii, one elevation signal (border or shadow, not both), underline tabs,
       lists for student data and tables only for officer/dense data, Inter/system sans. No decorative
       glass/backdrop blur, gradients, hover-lift, uppercase tracked eyebrow labels, or
       icon-in-rounded-square branding.
     - Copy is plain and task-first (sentence case, verbs for actions, errors say what to do).
     - WCAG 2.2 AA: contrast (checked by the token test), visible focus, 24px minimum target
       (design to 44px), keyboard use.
   - **Feel (interaction, Apple Fluid Interface principles)**:
     - **Zero tap latency**: immediate press feedback on pointerdown (`whileTap={{ scale: 0.97 }}`).
     - **Critically damped springs**: damping ratio 1.0, response 0.35-0.40s via `motion`
       (`lib/motion.ts` exports the only allowed springs). No bouncy or linear transitions.
     - **Interruptible and gesture-driven**: modals, sheets and menus can be interrupted mid-transition;
       sheets support drag-to-dismiss with a non-drag alternative.
     - **Direct manipulation and spatial continuity**: transitions show where content came from/goes.
     - **Reduced motion**: honour `prefers-reduced-motion` (`MotionConfig reducedMotion="user"` plus a
       global CSS rule); no motion that plays without a user action except one first-load skeleton fade.
     - Feel is applied to the neutral look: do not use blur, lift or stagger effects to express it.
     - Dark mode follows the OS only (`prefers-color-scheme`); there is no theme toggle.
   - Impeccable: use Operate mode with the pinned `PRODUCT.md`/`DESIGN.md`; run `critique` and `audit`
     before merging UI changes; avoid `bolder`/`overdrive`.
```
Also update the Testing paragraph: "UI PRs include Playwright screenshots at 375 and 1280, light and dark (and each preset once the preset phase lands)".

---

## 14. Skills, plugins and resources (recommend only; nothing installed)

| Resource | What / URL | Licence | Fit | Install (do not run yet) |
|---|---|---|---|---|
| **impeccable** (installed in `skills/impeccable`) | Critique/audit/polish/typeset/clarify commands, Operate mode | repo-local | Critique lens. Pin the brief first: `init`/`document` to write `PRODUCT.md` + `DESIGN.md` stating "LMS-agnostic campus companion, student-first, Operate mode, Inter/system sans allowed, neutral base with LMS presets". Use `critique`, `audit`, `quieter`, `distill`, `clarify`, `adapt`, `harden`; **avoid `bolder`, `overdrive`, `delight`**. | n/a |
| Anthropic `frontend-design` skill | https://github.com/anthropics/skills/tree/main/skills/frontend-design (SKILL.md read **[V]**; LICENSE **[U]**) | check | Weak fit (pushes a distinct visual identity); lists useful AI tells | Not needed; impeccable covers it |
| `@openedx/brand-openedx` | https://github.com/openedx/brand-openedx , npm 2.0.5 | AGPL-3.0 (GitHub) vs GPL-3.0-or-later (npm) | **Reference only** for the Open edX preset values; values are re-stated by hand (O6); no dependency | `npm view @openedx/brand-openedx` to inspect |
| `moodlehq/design-system` | https://github.com/moodlehq/design-system (`tokens/css/light.css`) | **[U]** | Reference for the Moodle preset values (re-stated by hand, no dependency) | none |
| `@instructure/ui-themes` | https://github.com/instructure/instructure-ui (`packages/ui-themes`) | MIT | Reference for the Canvas preset values (re-stated by hand) | none |
| `@openedx/paragon` | https://paragon-openedx.netlify.app/ , npm 23.23.2 | Apache-2.0 | **Do not adopt** (React <= 18 peer, Bootstrap 4); docs are a reference | n/a |
| Style Dictionary | https://www.npmjs.com/package/style-dictionary , 5.7.1 | Apache-2.0 | Optional; hand-written CSS is enough | `npm i -D style-dictionary` (optional, later) |
| Fonts | Inter, Noto Sans, Lato | SIL OFL assumed **[U: confirm]** | Self-hosted per preset | none |
| Playwright screenshots + axe | already in `frontend/package.json` | MIT/MPL | Visual regression + a11y | none |

Minimal recommended set: **impeccable + Playwright/axe (existing) + hand-written token CSS** with preset values re-stated from the references above.

---

## 15. Phased rollout (PR-sized steps)

Order: the **neutral base ships first**; LMS presets are a small later phase (Phase 10). Each step lists files, acceptance criteria and the e2e assertions it touches. All steps: `make frontend-qa`, relevant `frontend-e2e`, Playwright screenshots at 375 and 1280, light and dark, attached to the PR; check the section 3.2 student rules for each screen touched. Conventional commits, no scope.

**Phase 0: baseline and rules (no UI change)**
- PR 0.1 `docs: add ui design brief`: add `PRODUCT.md`, `DESIGN.md`; propose AGENTS.md wording from section 13.
- PR 0.2 `test: add visual regression screenshots`: `frontend/e2e/visual.spec.ts`, config for `toHaveScreenshot` (maxDiffPixelRatio 0.01, animations disabled, fixed viewport/time zone/clock, seed from `engage_seed_demo --flush`), baselines for 375/1280 x light/dark across all routes (clubs, club, events, event detail as officer, check-in modal, my activity, new club/event, login, 404). Extend axe to every screen.

**Phase 1: neutral tokens (colour un-hardcoded, structure unchanged)**
- PR 1.1 `refactor: introduce neutral design tokens`: `frontend/src/index.css` (`@theme`, section 7.1/7.2 values, dark under `prefers-color-scheme`), `themes/neutral.css`, `lib/theme.ts` (contrast guard; no network yet), token contrast unit test. Delete `.glass-*` dead CSS. Acceptance: ratios in 7.1 pass in the test; no `--pgn-*` anywhere.
- PR 1.2 `refactor: map components to semantic tokens`: scripted codemod of `stone-*/amber-*` and `dark:` classes in `components/**` to token utilities, reviewed per directory. Acceptance: zero `stone-`/`amber-` in `src/`; `dark:` variants only where a token cannot express it; screenshot diff confined to colour.

**Phase 2: primitives and motion (student-first states)**
- PR 2.1 `feat: neutral button, input and status badge`: `common/Button.tsx`, `Input.tsx`, `FormField.tsx`, `Badge.tsx` plus new `StatusBadge`; keep prop APIs; 44px primary actions; 16px inputs.
- PR 2.2 `feat: add alert, tabs, list row and empty state primitives`: new `common/Alert.tsx`, `Tabs.tsx`, `ListRow.tsx`, `StickyActionBar.tsx`; rewrite `EmptyState.tsx`, `Skeleton.tsx`; `DataTable.tsx` (officer density).
- PR 2.3 `refactor: retune motion and remove decorative effects`: `lib/motion.ts` (springs per section 8, delete stagger/cardHover/blur variants), `common/Modal.tsx` (solid scrim, y-translate, bottom sheet <640px, `useId`), reduced-motion rule. Acceptance: no `backdrop-blur`/`backdropFilter` in `src/`; zero e2e text changes.

**Phase 3: shell and navigation**
- PR 3.1 `feat: header, course context bar and tabs`: `shell/Header.tsx`, `UserMenu.tsx`, `ManageMenu.tsx`, `context/CourseContext.tsx` (read-only), new `shell/CourseBar.tsx`, `Breadcrumbs.tsx`. Updates e2e: `course-context.spec.ts` (nav names "Clubs Directory", "Campus Events", "My Involvement" if renamed; many specs use `getByRole("button", {name: "Manage"})`), `ui-flows.spec.ts`. Acceptance: tabs have visible labels at 375 and 44px+ height; back-to-course link present when launched from a course.

**Phase 4: lists (student core)**
- PR 4.1 `feat: clubs list`: `clubs/ClubDirectory.tsx`, replace `ClubCard.tsx` usage with `ListRow`, `CourseRecommendations.tsx`, `CourseSpaceSections.tsx`. e2e: "Discover Campus Clubs" (7 uses), "Failed to load student clubs", "Search clubs", "Clubs you can add", "Popular with people in your courses", "Course space", "Open space", "Leave space", "Join Club", "Joined".
- PR 4.2 `feat: events list with next up`: `events/EventsFeed.tsx`, `EventCard.tsx`, Next-up strip. e2e: "Campus Events & Activities" (4), "Upcoming Events/My RSVPs/Past Events" (button names become tabs: `getByRole("tab")`), `RSVP to Attend`, `Check In for`.

**Phase 5: detail pages**
- PR 5.1 `feat: club profile`: `clubs/ClubProfileView.tsx` (669 lines; split into sections/tabs), `ClubProfileModal.tsx`, `ClubEditModal.tsx`. e2e: club headings (4+), "Approve request from Jane Student", "Archive".
- PR 5.2 `feat: event detail and officer tools`: `events/EventDetailView.tsx` with sticky action bar and collapsed Officer tools. e2e: "Publish Event", "Rotate PIN/Token", "View Full Roster", "Download attendance (CSV)".

**Phase 6: check-in and roster**
- PR 6.1 `feat: check-in dialog with real code input`: `events/CheckInModal.tsx`. Keep `CHECKIN_PIN_LENGTH`. e2e strings: "Attendance Check-In", "Successfully checked in! Attendance recorded.", "Invalid check-in PIN.", "PIN Retry Drill".
- PR 6.2 `feat: roster and attendance table`: `events/OfficerRosterModal.tsx`, `clubs/CourseAttendancePanel.tsx` (compact density). e2e: attendance export spec.

**Phase 7: my activity**
- PR 7.1 `feat: my activity page`: `involvement/MyInvolvementView.tsx`, `YourCoursesSection.tsx`. e2e: "My Campus Involvement", "Your courses", "Count me in course recommendations", "Course data Engage holds", "Subscribe to Calendar".

**Phase 8: forms, login, errors**
- PR 8.1 `feat: create forms`: `manage/CreateClubPage.tsx`, `CreateEventPage.tsx`, `ManageGuards.tsx`. e2e labels ("Club", "Title", "Starts", "Ends", "Web address", "Club name", "Create event", "Create club", "New event", "New club"): **keep label text unchanged**.
- PR 8.2 `feat: login, 404 and forbidden`: `auth/LoginPage.tsx`, `common/NotFoundPage.tsx`, `ForbiddenPage.tsx`, `ErrorBoundary.tsx`, `deeplink/DeepLinkPicker.tsx` ("This selection has expired", "Team Blue"). e2e: login button regexes (24 uses of `/Log in with Campus edX/i`): decide copy once and update specs in the same PR; persona switcher ("Sign In as Learner/Officer") unchanged.

**Phase 9: institution branding from configuration**
- PR 9.1 `feat: brand settings in the tutor plugin`: `tutor-plugin/tutorengage/plugin.py` (settings in 5.4), tests in `tutor-plugin/tests/test_rendering.py`.
- PR 9.2 `feat: theme endpoint and runtime branding`: service settings validation + `GET /api/theme/` + SPA HTML inlining (`data-theme`, primary, logo), `make frontend-api-types`, `frontend/src/lib/theme.ts` institution override with contrast guard (5.3). Tests in `service/tests/`. Acceptance: invalid colour falls back with a logged warning; logo has `alt`; no flash of wrong theme.

**Phase 10: LMS presets (small)**
- PR 10.1 `feat: open edx preset`: `themes/openedx.css` (7.5 values), connector-kind default selection, per-preset token-contrast test, screenshots on the live Tutor stack, update `lti-openedx-iframe.spec.ts` fixture to observed Indigo values (white navbar + shadow, not `#00262b`). Open edX ships first.
- PR 10.2 `feat: moodle and canvas presets`: `themes/moodle.css`, `themes/canvas.css` (7.5 values, fonts self-hosted per preset), axe run per preset. Values marked [U] in 7.5 stay marked until checked against a real Moodle/Canvas install (O7).

**Phase 11: polish and optional continuity**
- PR 11.1 `refactor: remove leftovers`: delete unused motion exports, `lucide` icons only where meaningful, run impeccable `critique` and `audit`.
- PR 11.2 (optional) shared-element club row to profile transition.

### Visual regression approach
Playwright `toHaveScreenshot` on the seeded e2e DB with a fixed clock (`page.clock`), fixed time zone, `animations: "disabled"`, masked dynamic regions (PIN, timestamps), viewports 375x812 and 1280x900, `colorScheme` light and dark, Chromium only. Baselines updated deliberately per phase PR. From Phase 10 each preset gets one baseline set for clubs and event detail. Manual side-by-side with the Open edX learner dashboard and course home (Appendix A) is the Phase 10.1 acceptance check; it is a consistency check, not a pixel match.

### Keeping e2e/axe green
Keep `data-testid`s (`user-menu`) and ARIA names stable; when copy changes, change test strings in the same PR using the lists above; prefer role-based queries; run the axe checks for every new screen; do not rely on visual text in new tests when a role/name suffices.

---

## 16. Risks and open questions for the owner

Risks
1. Copy renames touch about 60 e2e assertions; bundle test edits with each PR (lists above).
2. A hex ramp generated from an arbitrary institution colour can fail contrast; the guard adjusts `--color-on-primary` and `--color-link` and warns, but very light brand colours (yellow) may be rejected. Canvas `#2B7ABC` passes only barely (4.55); the guard must not lighten it.
3. Presets drift if an LMS or institution restyles itself; Engage does not track them and says so in docs. Moodle/Canvas preset values come from default themes, not from any customised install.
4. Lists replacing cards removes some visual richness; mitigated with 56px rows, clear status, and the compact media row when a logo exists.
5. Dark palette is Engage's own and provisional; no LMS dark values were verified.
6. Self-hosting three font families adds licence checks and a few hundred KB of font files; browsers fetch only the active face, but verify in the build.
7. Visual regression on a seeded DB can be flaky around dates; fix the clock.
8. Status vocabulary (3.2 rule 2) must be mapped to the service's real states; do not invent a waitlist or new states.

Owner decisions (2026-11-03)
- O1. New window. Launches always open a new top-level tab (settled product decision); the course context bar stays compact.
- O2. **Neutral default theme; Open edX preset shipped first.** The default look is the neutral base in section 7.1 (primary `#1D5FA6`, Inter). The `openedx` preset (navy `#15376D`, Inter, 6/8px radii) is the first preset delivered; Moodle and Canvas follow. `ENGAGE_BRAND_PRIMARY_COLOR` and a logo override any preset. The default preset follows the connector kind.
- O3. Navigation names: "Clubs / Events / My activity".
- O4. `Organization.logo_url` and `cover_image_url` exist but are optional; use a compact media row when a logo is set, text-only rows otherwise.
- O5. Dark mode follows the OS only; no toggle (the earlier toggle proposal and `ENGAGE_ENABLE_DARK_TOGGLE` are removed).
- O6. Re-state brand-openedx values by hand in Engage's own tokens with an attribution comment; do not vendor or install brand-openedx. The same rule applies to Moodle and Instructure values.
- O7. **Moodle and Canvas values verified from primary sources on 2026-11-03** (Moodle: primary `#0F6CBF`, hover `#0C5699`, Noto Sans, `.5rem` radius, page `#F8F9FA`, from `moodle/moodle` Boost and `moodlehq/design-system`; Canvas: primary `#2B7ABC`, link `#0E68B3`, Lato, radii 2/4/8px, from `instructure-ui` canvas theme). Still **[U]** and to be checked against a real Moodle/Canvas install before the preset is called final: Moodle link and header colours, base font size, heading sizes; Canvas page background, header colour, which radius each control uses, brand colour of the live product (as opposed to the InstUI theme); LMS dark modes; Moodle design-system and font licences. Presets stay marked [U] in 7.5 until then.

---

## Appendix A: screenshot evidence
All in `/private/tmp/claude-501/-Users-danyal-Developer-edly-engage/d904a9bd-3e9f-4c07-b24f-4318fe67fdec/scratchpad/ui-audit/` (scratchpad, not committed; regenerate with the scripts `lms.mjs`, `eng.mjs`, `more.mjs`, `css.mjs` in the same folder).

Open edX (learner1): `lms-login-d.png`, `lms-login-m.png`, `lms-dashboard-d.png`, `lms-dashboard-m.png`, `lms-course-d.png`, `lms-course-m.png`, `lms-unit-engage-d.png`, `lms-unit-engage-m.png` (the Engage unit shows "View resource in a new window").
Engage (admin; d = 1280 light, m = 375 light, dd = 1280 dark): `eng-login-{d,m,dd}.png`, `eng-clubs-{d,m,dd}.png`, `eng-club-{d,m,dd}.png`, `eng-events-{d,m,dd}.png` (empty), `eng-events-MyRSVPs-{d,m}.png`, `eng-events-PastEvents-{d,m}.png` (empty), `eng-me-{d,m,dd}.png`, `eng-manage-{d,m,dd}.png`, `eng-newclub-{d,m,dd}.png`, `eng-newevent-{d,m,dd}.png`, `eng-usermenu-{d,m,dd}.png`.
Event screens (`ev.mjs`): `eng-events-rsvps-{d,m,dd}.png`, `eng-event-{d,m,dd}.png`, `eng-checkin-{d,m,dd}.png`, `eng-roster-{d,m,dd}.png`. Not captured: LMS dark mode (Indigo toggle click failed). No Moodle or Canvas install was available, so no Moodle/Canvas screenshots exist; their values come from source files only. `eng-manage-*`/`eng-usermenu-*` exist but menu contents were assessed from `ManageMenu.tsx`/`UserMenu.tsx`. Link colour `#006daa` is confirmed by the `--pgn-color-link-base` token.

## Appendix B: sources
Open edX
- Paragon repo: https://github.com/openedx/paragon ; docs https://paragon-openedx.netlify.app/ ; colours https://paragon-openedx.netlify.app/foundations/colors ; tokens https://paragon-openedx.netlify.app/foundations/design-tokens/ ; typography https://paragon-openedx.netlify.app/foundations/typography/
- brand-openedx: https://github.com/openedx/brand-openedx ; Tutor Indigo: https://github.com/overhangio/tutor-indigo
- npm registry (`https://registry.npmjs.org/<pkg>/latest`): `@openedx/paragon` 23.23.2, `@openedx/brand-openedx` 2.0.5, `@instructure/ui` 11.7.10, `style-dictionary` 5.7.1

Moodle (fetched 2026-11-03)
- Boost preset: https://raw.githubusercontent.com/moodle/moodle/main/public/theme/boost/scss/preset/default.scss (`$primary: $blue`, `$blue: $mds-color-blue-500`, `$border-radius: .5rem`, `$body-bg: $gray-100`, `$card-border-color`, `$input-border-color`, link decoration)
- Font stack: https://raw.githubusercontent.com/moodle/moodle/main/public/theme/boost/scss/moodle/font-stack.scss ; Noto Sans faces: https://raw.githubusercontent.com/moodle/moodle/main/public/theme/boost/scss/moodle/fonts.scss
- Moodle Design System tokens: https://github.com/moodlehq/design-system ; https://raw.githubusercontent.com/moodlehq/design-system/main/tokens/css/light.css (colours, `font-family-sans-serif: Noto Sans`, line heights); public docs https://design.moodle.com/ (JS app, not read) ; https://moodledev.io/general/designsystem/overview (search result, not opened)
- Moodle 4.5 dev notes (Bootstrap 5 bridge, Font Awesome 6): https://moodledev.io/docs/4.5/devupdate
- Navigation (4.0): https://docs.moodle.org/dev/Moodle_4.0_navigation_improvements (403 on direct fetch; content taken from search summaries) ; https://docs.moodle.org/400/en/Navigation ; https://docs.moodle.org/401/en/Navigation (listed in search results, not opened)

Canvas (fetched 2026-11-03)
- Instructure UI: https://github.com/instructure/instructure-ui ; https://instructure.design/ (JS app, no content)
- Canvas theme: https://raw.githubusercontent.com/instructure/instructure-ui/master/packages/ui-themes/src/themes/canvas/index.ts (`ic-brand-primary`, `ic-link-color`, `ic-link-decoration`)
- Colour primitives: https://raw.githubusercontent.com/instructure/instructure-ui/master/packages/ui-themes/src/legacySharedThemeTokens/colors/primitives.ts
- Typography: https://raw.githubusercontent.com/instructure/instructure-ui/master/packages/ui-themes/src/legacySharedThemeTokens/typography.ts (LatoWeb, sizes, weights)
- Borders: https://raw.githubusercontent.com/instructure/instructure-ui/master/packages/ui-themes/src/legacySharedThemeTokens/borders.ts (radii 2/4/8px)
- Navigation (secondary, from search results): https://community.canvaslms.com/docs/DOC-10603-how-do-i-use-the-global-navigation-menu-as-a-student (redirects to community.instructure.com, not fetched) ; https://lts-help.its.virginia.edu/a/1701896-global-navigation ; https://www.wilmu.edu/canvas/Canvas-Menus-Student.aspx

General
- WCAG 2.2: https://www.w3.org/TR/WCAG22/
- Anthropic skills: https://github.com/anthropics/skills ; https://raw.githubusercontent.com/anthropics/skills/main/skills/frontend-design/SKILL.md
- In-repo: `AGENTS.md`, `skills/impeccable/SKILL.md`, `skills/impeccable/reference/craft-floor.md`, `skills/impeccable/reference/mode-operate.md`, `frontend/src/index.css`, `frontend/src/lib/motion.ts`, `frontend/src/components/**`, `tutor-plugin/tutorengage/plugin.py`, `service/src/engage/lti/models.py`, `LICENSE`
