# Engage UI revamp plan: LMS-native look, Apple-fluid feel

Status: proposal for the owner. Nothing under `frontend/`, `service/` or `AGENTS.md` was changed by this audit.
Audit date: 2026-11-03. Evidence screenshots: see Appendix A. Sources: Appendix B.

Legend used throughout: **[V]** verified against a primary source or by running code in this repo/stack;
**[O]** observed in the live Tutor/Indigo install on this machine; **[U]** unverified or inferred, must be checked before relying on it.

---

> Consolidation note: this is the single review document. Inputs merged: my live-UI audit and code read, plus one advisor review of an earlier draft. I spawned no other design-review subagents. Advisor corrections applied: events do exist, hidden-element font sizes replaced, file:line citations re-grepped, unverified claims marked [U].

## 1. Executive verdict

**Yes, the current UI reads as generic "AI product UI", and it does not look like a companion of an LMS.** The functional UI is competent (focus management in `Modal.tsx`, `MotionConfig reducedMotion="user"` in `App.tsx:87`, axe tests in e2e), but the visual language is a 2024-era startup template: warm-grey "stone" neutrals everywhere, near-black primary buttons, pill tabs in a tray, pill filter chips, 16-24px radii, ghost-card shadows, an icon in a rounded square for the brand, an "official pass" ID card, uppercase tracked section labels, and marketing subheads. Placed next to Open edX it is visibly a different product: Open edX (Indigo theme) uses a navy brand (`#15376d`), Inter, 6-8px radii, underline tabs, flat white surfaces and dense, plain titles.

Concrete evidence **[O]** (live stack, Open edX Indigo theme, computed styles from the learner dashboard):

| Property | Open edX learner dashboard | Engage today |
|---|---|---|
| Primary action colour | `#15376d` navy (`--pgn-color-primary-base`), button radius 6px, height 30px, 14px/500 | `stone-900` near-black (`Button.tsx:35`), `rounded-xl` 12px (`Button.tsx:48-50`), 14px/500 |
| Link colour | `#006daa` | none distinct; links are stone |
| Type | Inter; page title 24px/700, course name 18px/700, body/links 16px, buttons 14px/500, meta 12px [O, visible elements only] | SF Pro/system stack (`index.css:5-7`), 14px body, H1 30px/800 |
| Page background | `#fff`, content on white, 1px/15% borders | `stone-50` page, white cards, 1px stone borders, soft shadows |
| Card | radius 8px, `0 0 0 1px rgba(0,0,0,.15)` | `rounded-2xl` (16px) x54 usages, `rounded-3xl` x16 [V: grep of `frontend/src`] |
| Tabs | text tabs with 2px underline (course MFE "Course / Progress / Dates") | tray of pill tabs with icons (`Header.tsx:92`, also in `EventsFeed.tsx`) |
| Header | white, 1px shadow, brand mark + text links, user menu right | white/80 + `backdrop-blur-md` (`Header.tsx:62`) |
| Dark mode | Indigo header toggle (`INDIGO_ENABLE_DARK_TOGGLE`, default true [V]) | OS `prefers-color-scheme` only via Tailwind `dark:` (442 `dark:` usages), no toggle, so it can disagree with the LMS |

Biggest structural finding **[O]**: in this install the Engage unit in the course outline renders as **"View resource in a new window"** (screenshot `lms-unit-engage-d.png`), consistent with `document_target = "window"` default in `service/src/engage/lti/models.py:233`. So learners usually meet Engage as a **standalone tab**, not an iframe. Engage therefore needs its own clear "you are in course X, return to the LMS" context bar and cannot assume the LMS chrome is around it. The existing e2e iframe fixture (`lti-openedx-iframe.spec.ts`, navbar `#00262b`) models a look that is not what the real LMS shows; update it to the observed Indigo values.

Honest counter-points (do not overcorrect): the interaction layer is mostly good (press feedback, focus trap, reduced motion). Several "AI tells" are cheap to remove (the `.glass-*` utilities in `index.css:20-40` have **zero usages** in `*.tsx` [V], so they are dead CSS; only 6 real `backdrop-blur` sites exist). The fix is a re-skin and a structure pass, not a rewrite.

### Goals
1. Engage looks native beside Open edX (Paragon/Indigo-aligned colours, type, density, nav, components) **and** can be re-themed for Moodle/Canvas without touching components.
2. Keep and sharpen the Apple Fluid Interface *feel* (owner requirement): immediate press feedback, critically damped ~0.35-0.4s springs, interruptible and direct-manipulation transitions, spatial continuity, reduced motion honoured.
3. Institutional tone: plain, task-first copy; higher information density; real tables for rosters.
4. WCAG 2.2 AA throughout; keep every existing e2e/axe test green or deliberately updated in the same PR.

### Non-goals
- No new features, no API changes (one small optional theme endpoint in Phase 9).
- Not adopting Paragon React components (reasons in section 3).
- Not removing the Apple Fluid Interface requirement: it is an owner requirement, kept alongside the LMS-native look (sections 2 and 13).
- No brand-new visual identity. "Distinctive" is explicitly *not* the goal for an LMS companion; familiarity is.

---

## 2. Two layers: LOOK vs FEEL

The owner wants both. They are independent and the plan keeps them separate so neither is sacrificed for the other.

| Layer | Source of truth | Rule |
|---|---|---|
| **LOOK** (colour, type, density, shape, nav, components, copy) | Open edX Paragon/Indigo [O/V], extended by a token layer so Moodle/Canvas themes can slot in | Native, institutional, flat, dense. No decorative glass, gradients, oversized radii, hero cards, uppercase eyebrow labels. |
| **FEEL** (press feedback, springs, interruptibility, gestures, spatial continuity, reduced motion) | Apple Fluid Interface principles as written in `AGENTS.md` | Keep. Applied to LMS-native visuals. |

Decision table for every current fluid-interface pattern that contributes to the "AI" look:

| Current pattern (file:line) | Keep interaction? | Change visual? | Justification |
|---|---|---|---|
| `tapScale` 0.97 on buttons (`Button.tsx:56`, `motion.ts:45`) | Keep | none | Zero-latency press feedback is a pure feel feature and invisible at rest. Keep scale 0.97 on buttons, 0.98 on large rows. |
| Spring modal entry (`modalDialogVariants`, `motion.ts:94`) | Keep, retune to true 0.35-0.4s | Drop scale-from-0.94 pop; use y-translate + opacity (sheet-like) so it feels attached to the trigger | Section 8 maths: today's response time is 0.31s, under the mandate. |
| Animated backdrop blur on overlay (`modalOverlayVariants` `backdropFilter` at `motion.ts:74-90`, `Modal.tsx:139`) | Keep scrim fade | **Remove blur**; scrim is a flat `rgba(0,0,0,.5)` (Paragon modals use a plain dark scrim [U: not verified in docs]) | Blur is the glassmorphism tell and costs paint on low-end school laptops. Interruptibility is unaffected. |
| Sticky header `bg-white/80 backdrop-blur-md` (`Header.tsx:62`) | Keep sticky | **Solid** `--surface` + 1px bottom shadow, exactly like the Open edX MFE header in `lms-dashboard-d.png` | Same affordance, no AI tell. |
| User/Manage menu popovers with blur + `rounded-2xl` (`UserMenu.tsx:169`, `ManageMenu.tsx:173`) | Keep (interruptible, keyboard) | Solid surface, 8px radius, 1px border + `--elev-2` shadow | Paragon dropdown pattern. |
| `cardHover` y:-3, scale 1.01 (`motion.ts:61`; used at `ClubCard.tsx:68`, `EventCard.tsx:75`, `MyInvolvementView.tsx:332,403`) | **Remove the lift**, keep press feedback | Hover = background tint + border darken | Hover-lift on every card is a template tell (also called out in Anthropic's frontend-design skill text [V], see section 4), and moving targets hurt pointer accuracy (WCAG 2.5.8 spirit). |
| `staggerContainer/staggerItem` list reveals (`motion.ts:143-164`, used in `ClubDirectory.tsx`) | Remove | n/a | Non-user-triggered motion on every load; delays real content. Keep exactly one orchestrated moment at most (first-load skeleton to content crossfade). |
| `gentleSpring` / `snappySpring` | Keep, retune | n/a | See section 8. |
| Check-in digit box pop `scale [1,1.08,1]` (`CheckInModal.tsx:100`) | Keep (direct feedback to a keypress) | Square-ish 6-8px boxes, primary focus ring | It answers a user action; allowed. |
| Swipe/drag on sheet (mobile) | Add | n/a | Apple "interruptible/gesture-driven": bottom sheet for modal-on-mobile with drag-to-dismiss **and** a visible Close button (WCAG 2.5.7 requires a non-drag alternative). |

---

## 3. Design principles for Engage as an LMS companion

1. **Native first.** When Open edX has a pattern (underline tabs, breadcrumb, outlined secondary button, info alert), use it. Engage should be mistaken for part of the platform in a screenshot.
2. **The institution owns the brand.** One primary colour + logo come from configuration; nothing in components hardcodes a hue.
3. **Task over marketing.** Page titles name the thing ("Clubs", "Events"), subheads only when they add a rule or a fact.
4. **Flat and dense.** 1px borders or a single soft shadow (never both), 4-8px radii, 14-16px text, list/table rows where data is tabular.
5. **Colour carries meaning.** Brand navy for action and selection; semantic colours only for status; category badges are neutral with a text label (colour alone never encodes category).
6. **Fluid, not flashy.** Motion answers a person's action; nothing animates by itself.
7. **Standalone-safe.** Always show the course/LMS context and a way back (the live launch opens a new window [O]).

---

## 4. Reference systems (verified findings)

### 4.1 Open edX: Paragon + Indigo + brand-openedx
- Paragon: Apache-2.0 **[V]**, npm `@openedx/paragon` latest **23.23.2**, modified 2026-10-27 **[V npm registry]**. **Peer dependencies: `react ^16.8.6 || ^17 || ^18` (no React 19)** and dependencies include `bootstrap ^4.6.2`, `react-bootstrap ^1.6.5`, `react-table ^7`, `react-popper`, `sass`, `style-dictionary ^4.4.0` **[V npm `latest` JSON]**. (Note: the `master` branch `package.json` seen on GitHub shows 20.18.1 and is stale; the npm `latest` data above is authoritative.)
- Tokens: `--pgn-*` CSS variables; colour names gray/light/dark/primary/brand/success/info/danger/warning plus accent-a/b, levels 100-900; conventions: fills 100, borders 200 (300 for icons), text 500/700/900, interactive 500 default / 700 hover / 900 active; "levels 500 and above are accessible on white and 100-level backgrounds" **[V Paragon colours page]**. Spacing base `1rem` **[O]**.
- Brand package: `@openedx/brand-openedx` 2.0.5 on npm, licence **GPL-3.0-or-later on npm vs AGPL-3.0 on its GitHub page** (conflicting, report both) **[V]**; contains logos, Style Dictionary token JSON (`paragon/tokens/core`, `paragon/tokens/themes/light`) and shipped `core.min.css`/`light.min.css` **[V]**.
- Indigo theme (Tutor plugin, **AGPL-3.0** **[V]**): `INDIGO_PRIMARY_COLOR` (default `#15376D`, **affects LMS/CMS only, not MFEs**), `INDIGO_ENABLE_DARK_TOGGLE`, `INDIGO_ENABLE_DYNAMIC_THEME`, `INDIGO_BRAND_CSS_BASE_URL` (MFE brand CSS), `INDIGO_FOOTER_NAV_LINKS`; **no logo setting** (replace image files) **[V]**. Learners can personalise five Paragon colours with WCAG contrast shown **[V]**.
- Observed in this install **[O]** (computed in Chromium on the learner dashboard): primary `#15376d`, primary-700 `#112c57`, success `#178253`, danger `#c32d3a`, warning `#ffd900`, info `#006daa`, link `#006daa`, body text `#454545` on `#fff`, gray-700 `#454545`, `--pgn-size-border-radius-base: 0.375rem`, computed body font `Inter, sans-serif`, button 6px radius/30px height/14px weight 500, card radius 8px with `0 0 0 1px rgba(0,0,0,.15)`. Do **not** call these "Paragon defaults"; they are this Indigo install's values.
- Patterns seen **[O]**: white header with 1px shadow, text nav links, bell + theme toggle + user dropdown on the right; learning MFE: two-line course title (org+code, course name), underline tabs "Course / Progress / Dates", a light-tinted "Pick up where you left off" banner with a navy button, outline "Expand all", sequence rows with check icons, a "Course Tools" link list in a side column; footer with "Powered by Tutor / Open edX". Screenshots in Appendix A.
- Paragon typography page lists `.h1-.h6`, `.lead`, `.small`, `.x-small`, `.micro`, display-1..4 but gives no px values **[V]**; visible sizes observed in this install: dashboard page title 24px/700, course name 18px/700, section heading 20px/700, links/body 16px, buttons and tabs 14px/500, meta 12px **[O]**.

### 4.2 Moodle
- Moodle's design system lives at design.moodle.com (formerly componentlibrary.moodle.com, 301) **[V redirect]**; the page is a JS app and returned no readable text, so its content is **[U]**.
- From Moodle source (`public/theme/boost/scss/preset/default.scss`, main) **[V]**: `$primary: $blue`, where `$blue: $mds-color-blue-500` (`mds` = Moodle Design System tokens; the hex was **not resolved [U]**); `$border-radius: .5rem`, `$border-radius-lg: .6rem`; imports `bootstrap`; the theme ships `colour-mode.scss`, `dark.scss`, `courseindex.scss`, `drawer.scss`. Bootstrap 5 is **inferred [U]** from `bs4-compat.scss` existing (a BS4 compatibility layer implies the base moved on).
- Navigation (primary top nav, secondary course tabs, left course-index drawer) is from general knowledge of Moodle 4+ and the file names above **[U for exact structure]**.

### 4.3 Canvas (Instructure UI)
- `@instructure/ui` 11.7.10, **MIT**, peer deps `react >=18 <=19` **[V npm]**; maintained (published 2026-11-02) **[V]**; theme tokens exist in `@instructure/ui-themes` / `@instructure/canvas-theme` **[V]**.
- Canvas palette values (legacy shared tokens, file path `legacySharedThemeTokens/colors/primitives.ts` **[V]**): grey11 `#F2F4F4`, grey14 `#D7DADE`, grey45 `#6A7883`, grey57 `#586874`, grey100 `#334451`, blue45 `#2B7ABC`, blue57 `#0E68B3`, green45 `#03893D`, orange45 `#CF4A00`, red45 `#E62429`. Canvas typeface was **not fetched [U]**; Canvas navigation (global left rail + course left menu) is **[U]**.

### 4.4 LTI tools in an LMS
- In this repo, Deep Linking validation requires `window` among accepted presentation targets (`service/src/engage/lti/services.py:901-905`) and `document_target` defaults to `window` (`lti/models.py:233`) **[V in repo]**. That LTI 1.3 launches can request `window`/`iframe`/`embed` via `launch_presentation` is general knowledge of the 1EdTech spec **[U: not fetched]**. Whether the LMS passes any theme/brand data in the launch is **[U]**; assume it does not and use explicit configuration (section 5).

### 4.5 Accessibility baseline (WCAG 2.2) **[V w3.org/TR/WCAG22]**
AA criteria used by this plan: 1.4.3 contrast (4.5:1 text, 3:1 large), 1.4.11 non-text contrast 3:1, 2.4.7/2.4.11 focus visible and not obscured, 2.5.7 dragging alternatives, 2.5.8 target size minimum 24x24 CSS px, 3.3.8 accessible authentication (no cognitive test; relevant to the PIN keypad: allow paste and typing). 2.3.3 Animation from Interactions is AAA; we honour it anyway via reduced motion.

### 4.6 Existing project lens: impeccable
`skills/impeccable/SKILL.md` has Operate mode for app UI ("scanability, consistency, native expectations outrank expression"; "a grey screen with one accent colour is the category default") and `reference/craft-floor.md` bans: eyebrow/kicker above headings, same-size icon+heading+text cards as page structure, ghost cards (border under soft shadow), glass/blur as decoration, hover-driven decoration, pills for non-small controls, card radius outside 12-16px, nested cards. Engage violates several (see section 6). Conflict to resolve: craft-floor calls "the platform sans" a failure for *own-world* pages; the skill's own rule "the brief wins" applies, and this brief pins Inter/system sans for LMS nativeness. Record that in `DESIGN.md`.

---

## 5. Theming architecture

### 5.1 Decision: Tailwind v4 + CSS-variable tokens (not Paragon components)

| Criterion | Tailwind + tokens (recommended) | Adopt `@openedx/paragon` components |
|---|---|---|
| React 19 | Works (current stack) | **Peer range stops at React 18 [V]**; would need `--legacy-peer-deps`/overrides and an unsupported combination |
| Bundle size | Tokens are a few KB of CSS | Pulls Bootstrap 4, react-bootstrap 1.x, FontAwesome, react-table 7, popper, sass [V deps]; heavy and duplicates `motion`/Tailwind |
| Visual fidelity to Open edX | High if tokens mirror Paragon roles | Exact |
| Fluid/Apple feel | Full control (motion on every control) | Bootstrap components are CSS-transition based; retrofitting springs/interruptibility is awkward |
| Licence | Own code, AGPL-3.0-or-later (repo `LICENSE` [V]) | Apache-2.0 [V]; generally AGPL-compatible one-way, confirm with counsel [U] |
| Moodle/Canvas theming | Swap token file | Paragon theming is Open edX specific |
| Maintenance risk | Ours | Active ("Maintained" badge, release 23.23.2 on 2026-10-27 [V]) but the React 19 gap is a blocker |

**Recommendation:** Tailwind with a token layer whose **role names mirror Paragon** (`--pgn-color-primary-500` semantics: fill 500, hover 700, active 900, tint 100, border 200) so a future automated sync from `@openedx/brand-openedx` token JSON is mechanical. Re-evaluate adopting Paragon only if a React-19-compatible release lands and the bundle impact is measured (unverified timeline). Instructure UI (MIT, React 18-19) is a viable *later* option for a Canvas skin but is not worth adding now.

### 5.2 Token layers (CSS variables, defined once in `frontend/src/index.css` under `@theme`)
1. **Primitive**: raw palette ramps (`--color-brand-100..900`, neutral ramp). Generated from one input hex (the brand primary) by a small build-time/runtime function (OKLCH lightness ladder) with contrast self-check; default ramp seeded from `#15376d`.
2. **Semantic**: `--surface`, `--surface-raised`, `--surface-tint`, `--border`, `--border-strong`, `--text`, `--text-muted`, `--link`, `--primary`, `--primary-hover`, `--on-primary`, `--success/--danger/--warning/--info` (+ `-bg`, `-text`), `--focus-ring`.
3. **Component**: `--btn-radius`, `--card-radius`, `--control-height`, `--elev-1/2`.
4. **Theme files**: `themes/openedx.css` (default), later `themes/moodle.css`, `themes/canvas.css`; applied via `data-theme` on `<html>`; light/dark via `data-color-scheme` (with `prefers-color-scheme` as the initial value and a user toggle, see 5.4).
Tailwind utility names map to semantic tokens (`bg-surface`, `text-muted`, `border-default`, `bg-primary`) so no component uses `stone-*`/`amber-*` again (today: 1010 `stone-*` class occurrences [V grep]).

### 5.3 Institution override (logo + primary colour) and the Tutor path
Today `tutor-contrib-engage` defines no branding settings (CONFIG_DEFAULTS in `tutor-plugin/tutorengage/plugin.py:19-35` contain host, DB, LTI, connector settings only [V]). Proposal:
- New Tutor settings: `ENGAGE_BRAND_PRIMARY_COLOR` (default `#15376D`, documented as "set to your `INDIGO_PRIMARY_COLOR`"; defaulting via `{{ INDIGO_PRIMARY_COLOR }}` may fail to render when Indigo is absent **[U]**), `ENGAGE_BRAND_LOGO_URL`, `ENGAGE_BRAND_NAME` (default "Engage"), `ENGAGE_THEME` (`openedx|moodle|canvas`), `ENGAGE_ENABLE_DARK_TOGGLE`.
- Service exposes them via the existing app settings (env vars) and a tiny public `GET /api/theme/` (primary colour, logo, name, theme id) fetched before first paint (or inlined into the SPA HTML template in `service/src/engage/spa`).
- Frontend derives the ramp from the primary hex, validates `--on-primary` contrast >= 4.5 (falls back to white/black automatically) and warns in the admin console if the chosen colour fails.
- Why not inherit from the LMS: Engage runs on its own origin (`ENGAGE_HOST`), so it cannot read the LMS `--pgn-*` variables, and `INDIGO_PRIMARY_COLOR` only affects LMS/CMS, not MFEs [V]. Whether Indigo's learner-personalised colours or `INDIGO_BRAND_CSS_BASE_URL` can be reused by an external app is **[U]**; `INDIGO_BRAND_CSS_BASE_URL` points at the published brand-openedx CSS, and Engage could optionally `<link>` that same URL to inherit `--pgn-*` tokens (works only if the brand CSS is public; test before promising).
- LTI launch carrying theme data: **[U]**; do not rely on it.
- Moodle/Canvas later: add a connector-level default theme id in the connector config (`ENGAGE_CONNECTOR_KIND` exists, `plugin.py:32`) and ship `themes/moodle.css` / `themes/canvas.css` with the verified values from 4.2/4.3 after the **[U]** hexes are resolved.

### 5.4 Light/dark
Default to the LMS preference where knowable, else OS. Add a two-state toggle in the user menu storing the choice in `localStorage` (wrapped in try/catch) and `data-color-scheme`; keep `prefers-color-scheme` as the initial value. Reason: Indigo has its own toggle [O], so OS-only dark mode can mismatch the LMS tab next to it. LMS dark mode was **not captured** (the Indigo toggle click failed in my script); verify Indigo dark values before finalising the dark table.

---

## 6. Diagnosis: top problems with evidence

| # | Problem | Evidence (screenshot / code) |
|---|---|---|
| 1 | Brand-less warm-grey "stone" palette; primary is near-black, so there is no institutional colour and nothing matches Open edX navy | `eng-clubs-d.png`; `Button.tsx:42-47`; 1010 `stone-*` uses |
| 2 | Pill-tab tray navigation with icons, and pill category chips | `Header.tsx:92`; `ClubDirectory.tsx:98-107`; `eng-clubs-d.png`; LMS uses underline tabs (`lms-course-d.png`) |
| 3 | Oversized radii and ghost cards (border + soft shadow) as the universal container | 54x `rounded-2xl`, 16x `rounded-3xl`; `eng-club-d.png`, `eng-me-d.png` |
| 4 | Brand icon in rounded square + "Student Life"; login page is a floating card with shadow and shield icon | `Header.tsx:17,68,76` (AcademicCrest, "Student Life"); `eng-login-d.png` |
| 5 | Marketing/AI-flavoured copy ("Discover Campus Clubs", "Explore active student organizations, engineering teams, and campus guilds.", "Official Pass", "Verified Attendance Ledger", "Protected by ... PKCE OAuth2") | `ClubDirectory.tsx:74-77`; `MyInvolvementView.tsx:175`; `eng-login-d.png`; `eng-me-d.png` |
| 6 | Dark "ID card" hero with big numbers (hero-metric template) and "OFFICIAL PASS" label | `eng-me-d.png`; impeccable craft-floor bans this |
| 7 | Uppercase tracked section labels (eyebrows) | `eng-club-d.png` ("ABOUT THE ORGANIZATION", "PENDING MEMBER REQUESTS"); 15 `uppercase` and 15 `tracking-wide(r/st)` occurrences [V grep] |
| 8 | Glass/blur and lift/stagger motion as decoration | `Header.tsx:62`, `Modal.tsx:139`, `UserMenu.tsx:169`, `ManageMenu.tsx:173`, `DeepLinkPicker.tsx:346`; `cardHover` x4 sites; `staggerItem` on directory; dead `.glass-*` CSS `index.css:20-40` |
| 9 | Low-density and sparse tables: roster/attendance as cards/modals; empty states as dashed boxes with icon tile; 1-2 items per page leaves a mostly empty screen | `eng-clubs-d.png`, `eng-me-d.png`, `OfficerRosterModal.tsx` (352 lines in a modal) |
| 10 | Accessibility weak spots in the visual layer: input fill `stone-100` on `stone-50` page has ~1.04:1 boundary (fails 1.4.11 for the control boundary unless the border does the work; border is transparent until focus, `Input.tsx:26`); placeholder `stone-400` on `stone-100` ~2.3:1 (approx., Tailwind v3 hex) | `eng-newevent-d.png`; computed with the script in section 7.3 |
| 11 | No course context in the shell beyond an amber pill on `md+`, hidden on mobile; no breadcrumb or "Back to course" | `Header.tsx:84`; `eng-clubs-m.png` |
| 12 | Mobile header collapses nav to icon-only tray with no labels (icon-only nav item names exist as `aria-label` but users cannot see them) | `eng-clubs-m.png` |

Positive: strong keyboard/focus handling, reduced motion via `MotionConfig` (`App.tsx:87`), skeletons exist, axe e2e exists.

Event screens (captured on a second pass; a first script wrongly concluded there were no events because event cards are buttons, not links; the live stack has one event, "Robot Build Night", under My RSVPs): event cards `eng-events-rsvps-d.png`; event detail with officer controls `eng-event-d.png`; check-in dialog `eng-checkin-d.png`; roster `eng-roster-d.png`. Findings: the officer panel is an amber tinted box with an uppercase tracked heading "OFFICER EVENT & ATTENDANCE CONTROLS" and a monospace PIN; event detail is one large `rounded-3xl` ghost card with an icon in a tile for each fact; the check-in dialog has a key-icon tile, heavy backdrop blur and a phone-passcode keypad on desktop, where a keyboard is faster. Keypad: `h-14` (56px) `rounded-2xl` keys in a 3-column grid capped at 260px (`CheckInModal.tsx:139-167`); the six digit boxes are `div`s, not an input.

---

## 7. Concrete tokens

### 7.1 Colour roles (light, `openedx` theme)
Values marked [O] are observed in the Indigo install; others are proposed and must pass the checks listed (ratios computed with the WCAG relative-luminance formula by a Node script on 2026-11-03).

| Role | Hex | Basis | Contrast |
|---|---|---|---|
| `--surface` (page) | `#FFFFFF` | [O] body bg | n/a |
| `--surface-subtle` (table header, sidebar) | `#F5F5F5` | proposed | text `#454545` on it 8.79 |
| `--surface-tint` (banner) | `#F2F7F7` | proposed, close to the tinted banner in `lms-course-d.png` (hex not sampled [U]) | `#15376D` on it 10.80 |
| `--text` | `#1F1F1F` | proposed (Indigo headings are black [O]) | 16.48 on white |
| `--text-body` | `#454545` | [O] | 9.59 on white |
| `--text-muted` | `#5E5E5E` | proposed | 6.48 on white, 5.95 on `#F5F5F5` |
| `--border` (decorative) | `#D9D9D9` | proposed (Indigo card uses black 15% alpha [O]) | 1.41 (decorative only, never sole control boundary) |
| `--border-control` (inputs) | `#767676` | proposed | 4.54 on white, 4.17 on `#F5F5F5` (passes 3:1) |
| `--primary` / hover / on-primary | `#15376D` / `#112C57` / `#FFFFFF` | [O] | 11.67 / 13.80 |
| `--link` | `#006DAA` | [O] | 5.57 on white |
| `--success` (fill) / text on tint | `#178253` [O] / `#0F6B43` on `#E6F4EC` | text on tint 5.78; `#178253` on `#E6F4EC` is only 4.25 so do **not** use it for small text on tint |
| `--danger` | `#C32D3A` [O] | 5.59 on white; `#A8222E` on `#FBEAEC` 6.16 |
| `--warning` | fill `#FFD900` [O], text `#1F1F1F` on it (11.91); warning text on tint `#7A5C00` on `#FFF8DB` 5.87 | `#FFD900` as text on white is 1.38, **fails**: background only |
| `--info` | `#006DAA` [O] | on `#E5F1F7` 4.85 |
| `--focus-ring` | 2px `#15376D` + 2px white offset (dual) | works on light and tinted surfaces; 3:1 non-text satisfied |

Dark (proposed, **Indigo dark values not captured [U]**, so treat as provisional): bg `#121417`, surface `#1B1F24`, text `#E6E6E6` (13.27 on surface), muted `#A8AEB5` (7.40), primary `#7FA8E8` (6.84 on surface; button text `#0B1B36` on it 7.08), link `#6CB8E6` (7.60), success `#4CC38A` (7.48), danger `#FF8A94` (7.35), control border `#7A8594` (4.42 on surface, 4.93 on bg). The first draft border `#5A6370` was only 2.72 and was rejected.

Category badges: replace the per-category hue set (blue/amber/emerald/purple/pink/sky/violet in `Badge.tsx:31-66`) with one neutral badge (`--surface-subtle` bg, `--text-body`, 1px `--border`); the category is conveyed by its text. Reserve colour for status: Published (success), Draft (neutral outline), Pending (warning), Cancelled/Archived (danger/neutral).

### 7.2 Type scale (Inter, falling back to system sans; self-host Inter with `font-display: swap`)
Observed Indigo: Inter; page title 24px/700, section heading 20px/700, body 16px, button/tab 14px/500 [O]. Match that scale: page title 24/32 700 (mobile 22/28), section heading 20/28 700, subsection 16/24 600, body 14/20 (16/24 on touch for inputs to avoid iOS zoom), small 12/16 for meta only (never below 12), tabular figures (`font-variant-numeric: tabular-nums`) for times, counts, PINs. Max measure 70ch for prose. No uppercase tracked labels; section labels are normal-case 600 weight.

### 7.3 Spacing, radii, elevation, motion
| Token | Value | Basis |
|---|---|---|
| Space scale | 4, 8, 12, 16, 24, 32, 48 (`--space-1..7`); layout gutter 16 mobile / 24 desktop | Paragon spacer 1rem [O] |
| Radius | 4px (badges, checkboxes), 6px (buttons, inputs, `--pgn-size-border-radius-base` 0.375rem [O]), 8px (cards, menus, dialogs) | [O]; Moodle 0.5rem [V] |
| Elevation | `--elev-0` none (border only), `--elev-1` `0 1px 2px rgba(0,0,0,.08)` header/cards (choose border **or** shadow per surface, never both), `--elev-2` `0 4px 12px rgba(0,0,0,.15)` menus, `--elev-3` dialogs | craft-floor "declare elevation once" |
| Control height | 36px default (Paragon 30px is below comfortable touch), 44px on touch primary actions | WCAG 2.5.8 needs 24px minimum; 44 is the Apple/WCAG 2.5.5 AAA ideal |
| Motion durations | press 80ms ease-out; hover colour 120ms; menus/popovers spring (0.35s response, zeta 1); dialog/sheet spring 0.38s; page change no animation or 150ms crossfade | Section 8 |
| Breakpoints | 375 base, 768, 1024, content max-width 1200 | matches Open edX content widths in screenshots |

Contrast script used: Node WCAG formula, scripts `c.js`/`c2.js` in the scratchpad `ui-audit/` folder (not committed). Re-implement as a unit test over the token file in Phase 1 so ratios are enforced in CI.

---

## 8. Motion: what to remove, keep, and retune

Spring arithmetic (response T = 2*pi/sqrt(k/m), damping ratio zeta = c/(2*sqrt(k*m))), computed 2026-11-03 **[V]**:

| Config (`frontend/src/lib/motion.ts`) | k / c / m | zeta | T (s) | vs AGENTS.md mandate (zeta 1.0, 0.35-0.40s) |
|---|---|---|---|---|
| `fluidSpring` | 380 / 38 / 0.9 | 1.03 | 0.306 | too fast (under 0.35) |
| `snappySpring` | 500 / 45 / 0.8 | 1.12 | 0.251 | too fast, over-damped (use only for micro) |
| `gentleSpring` | 280 / 32 / 1.0 | 0.96 | 0.375 | in range, slightly under-damped |

Proposed: `fluidSpring = { type:"spring", stiffness:273, damping:33, mass:1 }` (zeta 1.00, T 0.38s) and a `quickSpring` (stiffness 322, damping 36, mass 1: zeta 1.00, T 0.35s) for menus. Alternatively Motion's `visualDuration`/`bounce:0` API may express this directly **[U: verify in Motion 12 docs before using]**.

Remove: stagger/list reveals, `cardHover` lift, hover scale on logos (`ClubCard.tsx:78` `group-hover:scale-105`), animated backdrop blur, pop-in alert scale, `animate-spin` kept for loaders only.
Keep: tap feedback, dialog/menu springs (retuned), skeleton shimmer (static under reduced motion), digit-box pop on keypress.
Add: bottom-sheet drag-to-dismiss on mobile (with Close button), shared-element continuity for club list row to club profile header only if it is interruptible and trivial (optional, behind Phase 10).
Reduced motion: `MotionConfig reducedMotion="user"` exists [V `App.tsx:87`], but it only disables transform/layout animation, not CSS transitions or opacity; add a global `@media (prefers-reduced-motion: reduce)` rule setting `transition-duration: 0.01ms` and `animation: none` for non-essential animation (spinner replaced by static "Loading" text or a slow opacity pulse).

---

## 9. Information architecture and navigation

### 9.1 Changes
- Header becomes two layers like the learning MFE: (a) **platform bar**: logo/name, user menu, theme toggle; (b) **course context bar** when launched from a course: `Course name (CODE)` and a "Back to course" link to the LMS (URL from the launch/`contexts`); text breadcrumb `Course name / Clubs`. Mobile: context bar collapses to a single truncated line with the back arrow; never hidden.
- Primary navigation: **underline tabs with labels** (Clubs, Events, My involvement) below the header (as Open edX "Course/Progress/Dates"), not icon pills. On mobile they stay as scrollable text tabs (labels visible, 44px tall), no icon-only mode.
- "Manage" becomes a secondary button "Create" with menu (visible only to staff/officers) next to the page title where relevant, not a header utility; keeps `ManageMenu` keyboard behaviour.
- Page header pattern: breadcrumb, H1, optional one-line description only if it states a rule, page-level actions right-aligned.
- Rename for plain language: Clubs Directory to **Clubs**; Campus Events to **Events**; My Involvement to **My activity** (open question O3).

### 9.2 Wireframes (desktop 1280 / mobile 375)

Shell + Clubs (desktop):
```
+--------------------------------------------------------------------------------+
| (logo) Engage                                  [dark/light]  learner1 v        |  white, 1px shadow
+--------------------------------------------------------------------------------+
| Engage ENG101 · Engage Demo Course                         < Back to course    |  context bar (surface-tint)
+--------------------------------------------------------------------------------+
| Clubs   Events   My activity                                  [ Create v ]     |  underline tabs
|--------                                                                        |
| Home / Clubs                                                                   |
| Clubs                                                                          |
| [ Search clubs                   ]  Category [ All v ]  Sort [ Name v ]        |
|                                                                                |
| Name               Category        Members  Status                 Action      |
| ------------------------------------------------------------------------------ |
| Debate Society     Academic             0   Pending your approval  [Request]   |
| Robotics Club      Eng. & Tech          2   Member                 [Leave]     |
|                                                       1-2 of 2   < 1 >         |
+--------------------------------------------------------------------------------+
```
Mobile: same bars stacked; rows become a list: name (16/600), meta line `Academic · 2 members`, status text and a 44px action button on the right; filters in a single "Filter" button opening a bottom sheet.
```
+-----------------------+
| Engage       learner1 v|
| < ENG101 Demo Course  |
| Clubs  Events  Activity|
|=======                |
| [Search clubs       ] |
| [Filter (1)]          |
| Robotics Club         |
| Eng. & Tech · 2 members  [Leave]
| Debate Society        |
| Academic · 0 members     [Join]
+-----------------------+
```
Why a table/list instead of a card grid: the card grid with two items wastes the page (`eng-clubs-d.png`) and has uniform "icon + heading + text" cards that impeccable bans; Open edX itself uses one card per course only because courses have thumbnails. If clubs have real logos/cover images keep a compact "media list" row, not a tall card.

Club profile (desktop):
```
Home / Clubs / Debate Society
Debate Society                         [Join club] [Edit] [Archive v]
Academic · 0 members · Officer access           (neutral badges, no hues)
-------------------------------------------------------------------
Overview | Events | Members | Requests (1)       (underline tabs, officer-only tabs hidden for members)
-------------------------------------------------------------------
Competitive debating.                         | Officers
                                              | No officers listed
Pending requests (1)
 learner1   Requested 2 Nov 2026     [Decline] [Approve]
```
Removes the 256px black hero banner (`eng-club-d.png`), the floating avatar overlap and the big rounded card; header is a text block with a 48px logo. Mobile: tabs scroll, actions collapse into one "Actions" menu except the primary.

Events list (desktop): date-grouped table.
```
Events     [Upcoming] [My RSVPs] [Past]   (underline tabs inside page)
[Search] [Club v] [Category v]
Date          Event                         Club       Where        Status    Action
Wed 4 Nov     Autonomous rover showcase     Robotics   Quad Lab 101  RSVP'd   [Check in]
 6:00-8:00 PM GST (Asia/Dubai)
```
Mobile: grouped list under date headings (`Wed 4 November`), each row 2 lines + action.

Event detail with officer controls (desktop):
```
Home / Events / Autonomous rover showcase
Autonomous rover showcase                    [RSVP] | officers: [Publish] [Edit v]
Wed 4 Nov 2026, 6:00-8:00 PM (Asia/Dubai) · Quad Lab 101 · 12 of 40 going · Robotics Club
-------------------------------------------------------------------
Details | Attendance (officers)
Agenda text ...                              | Check-in PIN (officers)
                                             | 4 8 1 9 2 7  [Copy] [Rotate]
Attendance table: Name | RSVP | Checked in | Time ... [Download CSV]
```
Check-in (all sizes): modal on desktop (it is a short, protected-focus task, so a modal is justified), bottom sheet on mobile.
```
Check in to Autonomous rover showcase
Enter the 6-digit code shown by the event officer.
[ _ ][ _ ][ _ ][ _ ][ _ ][ _ ]     (6 boxes, 44x52, 6px radius, one real <input inputmode=numeric autocomplete=one-time-code>)
 1  2  3 / 4  5  6 / 7  8  9 / _  0  <x   (keypad kept on touch only; hidden when a hardware keyboard is detected)
[Cancel]  [Check in]                  inline error: "That code is not valid. Check it with the officer and try again."
```
Keep tactile keypad springs and press feedback (Apple feel), square off the keys (8px), make the underlying control a real input so paste, SMS autofill, screen readers and 3.3.8 work.

My activity (desktop): remove the dark pass card.
```
My activity
Summary: 1 club · 1 RSVP · 0 attended                (plain text row, not a hero)
Clubs         table: Club | Role | Since
Course spaces list or "You are not in any course spaces. They appear after your LMS enrolment syncs."
Attendance    table: Event | Club | Date | Checked in
Calendar      [Subscribe to calendar]   (link row)
Privacy       switch "Include me in course recommendations" + disclosure "What Engage stores"
```
Manage forms (new club/event): single column, max 640px, labels above, helper text below, required marker, grouped fieldsets ("Basics", "Schedule", "Capacity"), sticky footer with `Cancel` (secondary) and `Create event` (primary); date inputs with explicit time zone line kept.

Login: plain centred panel on `--surface-subtle`, institution name/logo, one primary button "Sign in with Open edX" (platform name from theme), short helper line. Remove "Protected by ... PKCE OAuth2" (jargon). Keep e2e-visible dev persona switcher styling distinct and clearly labelled "Development only".

---

## 10. Component-by-component spec

| Component | Before (file) | After | Key rules |
|---|---|---|---|
| Button | `common/Button.tsx` black primary, `rounded-xl`, 5 variants | Primary navy `--primary`, secondary outline (navy text + 1px navy), tertiary text, danger, 6px radius, 36px height (44 on touch), loading keeps width; keep `whileTap` 0.97 | Focus ring dual; disabled = reduced contrast **plus** `aria-disabled` where tooltips explain why; icon-only gets `aria-label` and 36x36 min |
| Input / Select / Textarea / FormField | `Input.tsx` (grey fill, transparent border), `FormField.tsx` | White fill, 1px `--border-control`, 6px radius, hover border darkens, focus ring; label above (14/600), helper (12-14 muted), error text + icon + `aria-describedby`; native `<select>` styled, not custom | Required indicator; error summary at form top on submit; 16px font on touch |
| Search | `SearchInput` | Same input with leading icon, clear button 24x24 min target | `role="search"` |
| Badge | `common/Badge.tsx` 14 hue variants, pills | Two kinds: *Status* (success/warning/danger/info/neutral) and *Label* (neutral); 4px radius; text always carries meaning; no category colours | Keep `BadgeVariant` names to avoid churn; map all category variants to neutral |
| Tabs | pill tray in `Header.tsx`, `EventsFeed.tsx` | `Tabs` component (underline, 2px primary active, `role=tablist` for in-page, `<nav>` links for page nav); roving tabindex; sliding underline uses a spring (feel) | Visible labels at all widths |
| Card | ad hoc `rounded-2xl border shadow` | Only for self-contained objects (a course space panel, a form section). 8px radius, border **or** shadow; never nested | Prefer lists/tables |
| Table | none (cards/modals) | New `DataTable`: sticky header on `--surface-subtle`, 44px rows (36 dense), sort buttons with `aria-sort`, zebra off, row hover tint, numeric columns right-aligned tabular, mobile becomes list via CSS grid (`<table>` semantics kept on desktop); caption or `aria-label` | Used for roster, attendance, clubs, events, memberships |
| List row | `ClubCard`, `EventCard`, memberships | `ListRow` (title link, meta, trailing action); full-row hit area using stretched link pattern already in `ClubCard.tsx:102-109` | Press feedback 0.98 on touch only |
| Alert | ad hoc red/green boxes (`CheckInModal`, `ClubDirectory` error) | `Alert` (info/success/warning/danger) like Paragon alerts: tinted bg `-bg`, 1px border, icon + title + body + optional action; `role="alert"` only for errors | Contrast per 7.1 |
| Toast | none | Optional `Toast` for background results (RSVP saved), 5s, pausable, `role="status"`, Close button | Not for errors needing action |
| Modal | `Modal.tsx` blur + `rounded-2xl` | Solid scrim, 8px radius, title + Close (X) 36px, footer actions right-aligned (primary right), spring y/opacity, focus trap kept; becomes bottom sheet below 640px with drag handle + Close button | Keep Escape, focus restore, `aria-labelledby` (fix id collision when two modals exist: use `useId`) |
| Empty state | `EmptyState.tsx` dashed box, icon tile | Plain block: 16/600 title, one sentence of what to do, primary/secondary action, no tile, no dashed border; inline variant for tables ("No attendees yet") | Task-first copy |
| Loading | `Skeleton.tsx` | Keep skeletons shaped like final rows/tables; static in reduced motion | `aria-busy` on region |
| Error | `ErrorBoundary`, `NotFound`, `Forbidden` | Page-level `Alert`-style panels with plain cause + retry/back link; no centred hero icons | Names the problem and recovery |
| Check-in keypad | `CheckInModal.tsx` | As in section 9.2 | Real input, paste works |
| Manage menu / User menu | `ManageMenu.tsx`, `UserMenu.tsx` | Solid dropdown, 8px radius, 40px items, section dividers, user menu shows name, email, role as plain text (no initials avatar disc needed; optional 32px avatar), items: Theme, Log out | Arrow-key navigation, Esc, focus return |
| Brand mark | `AcademicCrest` in `Header.tsx` | Institution logo (theme) or wordmark "Engage"; no shield icon, no "Student Life" tagline | Logo `alt` = institution name |
| Footer | none | Minimal: "Engage" version/help link; optional | n/a |

---

## 11. Copy and tone

Principles: plain words, verbs for actions, state what happened and what to do next, no superlatives, no "campus guilds", no "official", no security jargon on login, sentence case, dates as `Wed 4 Nov 2026, 6:00-8:00 PM GST`.

| Current string (file) | Proposed |
|---|---|
| "Discover Campus Clubs" (`ClubDirectory.tsx:77`) | "Clubs" |
| "Explore active student organizations, engineering teams, and campus guilds." | (remove) or "Join a club to see its events and check in." only if useful |
| "Search clubs, tags, or topics..." | "Search clubs" |
| "All Clubs" chip | Category select with "All categories" |
| "Failed to load student clubs" | "Clubs could not be loaded. Check your connection and try again." + Retry |
| "Campus Events & Activities" / "Join workshops, guest lectures, hackathons..." | "Events" |
| "No upcoming events scheduled / Check back later for newly announced..." | "No upcoming events. Events from your clubs appear here once they are published." |
| "My Campus Involvement" / "Your official record of student organization memberships and verified event attendances." | "My activity" / "Clubs you belong to and events you attended." |
| "Official Pass", "Verified Attendance Ledger" | "Summary", "Attendance" |
| "No verified attendances yet / Attend campus events and check in with the 6-digit PIN to record your verified attendance here." | "No attendance recorded. Check in at an event with the code the officer shows." |
| "Engage Campus Life / Sign in with your campus credentials to access student organizations, events, and involvement." | "Sign in to Engage" / "Use your Open edX account." |
| "Protected by university single sign-on & PKCE OAuth2 authentication." | (remove) |
| "Log in with Open edX" | "Sign in with Open edX" (**e2e matches `/Log in with Campus edX/i`; change tests with the string**) |
| "Back to Directory" | breadcrumb "Clubs" |
| "Verifying check-in..." | "Checking in..." |
| "Successfully checked in! Attendance recorded." | "You are checked in." (e2e asserts old text) |
| "Invalid check-in PIN." | "That code is not valid. Ask the officer to confirm it." (e2e asserts old text) |
| "Archive Club" | "Archive club" (sentence case); confirm dialog states consequence |
| "Join Club" / "RSVP to Attend" | "Join club" / "RSVP" |

---

## 12. Accessibility plan (WCAG 2.2 AA)

- **Contrast**: every text/background pair in section 7.1 computed; add a token unit test that fails CI under 4.5:1 (text) / 3:1 (UI). Remove `placeholder:text-stone-400` usage; placeholder uses `--text-muted`.
- **Control boundaries** (1.4.11): input border `#767676`, never transparent.
- **Focus** (2.4.7, 2.4.11): one global `:focus-visible` dual ring; sticky header/footers must not hide focused elements (`scroll-padding-top` equal to header height, tested in e2e with a keyboard tab sweep). Replace `focus-visible:outline-none focus-visible:underline` only-underline focus in `ClubCard.tsx:106`.
- **Target size** (2.5.8): minimum 24x24, design 36-44; the modal Close (`p-1.5` + 16px icon = 28px) becomes 36px; clear-search button gets 24px+.
- **Dragging** (2.5.7): bottom-sheet drag always paired with Close button.
- **Authentication** (3.3.8): check-in PIN accepts paste and `autocomplete="one-time-code"`.
- **Keyboard**: tabs roving tabindex, menus arrow keys, modal trap (exists), table sort via buttons.
- **Semantics**: nav landmarks labelled, headings in order, `aria-current="page"` on tabs, live region for RSVP/check-in results, `lang` attribute, unique ids via `useId` (`Modal.tsx` hardcodes `modal-title`).
- **Colour not sole signal**: status badges include text/icon; category badges neutral.
- **Motion**: reduced-motion rules (section 8).
- **Responsive/zoom**: 320px reflow, 200% zoom, text-only resize; no horizontal scroll except data tables with a labelled scroll region.
- **Testing**: keep `@axe-core/playwright` (e2e/ui-flows) and extend to every screen in both colour schemes (WCAG 2.0/2.1/2.2 A/AA tags) plus a manual screen-reader pass (VoiceOver, NVDA) per phase.

---

## 13. AGENTS.md change (keep both requirements)

Replace the current bullet "4. Apple Fluid Interface & Impeccable UI Craft" with:

```md
4. **LMS-native look + Apple Fluid feel** (two independent requirements; both are mandatory):
   - **Look (visual language)**: Engage is a companion to an LMS, so it must look native next to
     Open edX (Paragon/Indigo roles) and be re-themeable for Moodle/Canvas.
     - Use only semantic design tokens (`bg-surface`, `text-muted`, `bg-primary`, ...); never raw
       palette classes (`stone-*`, `amber-*`) or hex values in components.
     - Brand primary and logo come from configuration; default theme matches Open edX Indigo.
     - Flat, dense, institutional: 4-8px radii, one elevation signal (border or shadow, not both),
       underline tabs, tables for tabular data, Inter/system sans. No decorative glass/backdrop blur,
       gradients, hover-lift, uppercase tracked eyebrow labels, or icon-in-rounded-square branding.
     - Copy is plain and task-first (sentence case, verbs for actions, errors say what to do).
     - WCAG 2.2 AA: contrast, visible focus, 24px minimum target (design to 36-44px), keyboard use.
   - **Feel (interaction, Apple Fluid Interface principles)**:
     - **Zero tap latency**: immediate press feedback on pointerdown (`whileTap={{ scale: 0.97 }}`).
     - **Critically damped springs**: damping ratio 1.0, response 0.35-0.40s via `motion`
       (`lib/motion.ts` exports the only allowed springs). No bouncy or linear transitions.
     - **Interruptible and gesture-driven**: modals, sheets and menus can be interrupted mid-transition;
       sheets support drag-to-dismiss with a non-drag alternative.
     - **Direct manipulation and spatial continuity**: transitions show where content came from/goes.
     - **Reduced motion**: honour `prefers-reduced-motion` (`MotionConfig reducedMotion="user"` plus a
       global CSS rule); no motion that plays without a user action except one first-load skeleton fade.
     - Feel is applied to the LMS-native look: do not use blur, lift or stagger effects to express it.
   - Impeccable: use Operate mode with the pinned `PRODUCT.md`/`DESIGN.md`; run `critique` and `audit`
     before merging UI changes; avoid `bolder`/`overdrive`.
```
Also update the Testing paragraph: "UI PRs include Playwright screenshots at 375 and 1280, light and dark".

---

## 14. Skills, plugins and resources (recommend only; nothing installed)

| Resource | What / URL | Licence | Maintenance | Fit | Install (do not run yet) |
|---|---|---|---|---|---|
| **impeccable** (already installed in `skills/impeccable`) | Critique/audit/polish/typeset/clarify commands, Operate mode | repo-local | n/a | Use as the critique lens | n/a. Pin the brief first: run its `init`/`document` to write `PRODUCT.md` + `DESIGN.md` stating "LMS companion, Open edX-native, Operate mode, Inter/system sans allowed, brand = navy". Use `critique`, `audit`, `quieter`, `distill`, `clarify`, `adapt`, `harden`; **avoid `bolder`, `overdrive`, `delight`** (they push distinctiveness). |
| Anthropic `frontend-design` skill | https://github.com/anthropics/skills/tree/main/skills/frontend-design (SKILL.md read **[V]**; LICENSE.txt **not read [U]**; repo says many skills Apache-2.0 but frontend-design not stated) | check LICENSE.txt | active repo | **Weak fit, optional.** Its text pushes "a distinct visual identity... take aesthetic risk" which contradicts LMS-native, though it does helpfully list AI tells (hover transitions on every card, eyebrow labels, numbered markers, stagger entrances) | `/plugin marketplace add anthropics/skills` (README **[V]**), then install the bundle that contains it; which bundle includes `frontend-design` is **[U]** (README shows `document-skills` and `example-skills`). Not needed since impeccable already covers it. |
| `@openedx/brand-openedx` token JSON | https://github.com/openedx/brand-openedx , npm 2.0.5 | AGPL-3.0 (GitHub) vs GPL-3.0-or-later (npm); compatible with AGPL-3.0-or-later repo but confirm | updated 2026-07-10 | **Best source of truth for token values**; copy/derive the JSON into `themes/openedx.css` (no runtime dependency) | `npm view @openedx/brand-openedx` to inspect; if vendoring, `npm pack @openedx/brand-openedx` into a scratch dir (do not add as dependency) |
| `@openedx/paragon` | https://paragon-openedx.netlify.app/ , npm 23.23.2 | Apache-2.0 | active | **Do not adopt components** (React <= 18 peer, Bootstrap 4); use docs as reference | `npm i --save @openedx/paragon` (**not recommended**) |
| Style Dictionary | https://www.npmjs.com/package/style-dictionary , 5.7.1 | Apache-2.0 | active (2026-10-24) | Optional: only if the token JSON sync from brand-openedx is automated; otherwise a hand-written CSS file is enough | `npm i -D style-dictionary` (optional, later) |
| `@instructure/ui` / `@instructure/canvas-theme` | https://instructure.design/ , 11.7.10 | MIT | active (2026-11-02), React 18-19 | Reference for a future Canvas theme; do not install now | `npm i @instructure/ui` (not now) |
| Playwright screenshots + axe | already in `frontend/package.json` (`@playwright/test`, `@axe-core/playwright`) | MIT/MPL | active | Visual regression + a11y | none |
| Moodle design system | https://design.moodle.com/ | **[U]** | **[U]** | Reference only (content not machine-readable) | none |

Minimal recommended set: **impeccable (existing) + Playwright/axe (existing) + a vendored copy of brand-openedx token values**. Everything else is optional.

---

## 15. Phased rollout (PR-sized steps)

Each step lists files, acceptance criteria and the e2e assertions it touches. All steps: `make frontend-qa`, relevant `frontend-e2e`, Playwright screenshots at 375 and 1280, light and dark, attached to the PR. Conventional commits, no scope.

**Phase 0: baseline and rules (no UI change)**
- PR 0.1 `docs: add ui revamp plan and design brief`: add `PRODUCT.md`, `DESIGN.md`; propose AGENTS.md wording from section 13.
- PR 0.2 `test: add visual regression screenshots`: `frontend/e2e/visual.spec.ts`, config for `toHaveScreenshot` (maxDiffPixelRatio 0.01, animations disabled, fixed viewport/time zone/seed from `engage_seed_demo --flush`), baselines for 375/1280 x light/dark across all routes (clubs, club, events, event detail as officer, check-in modal, my activity, new club/event, login, 404). Also extend axe to every screen. Acceptance: baselines committed, CI green. Baselines come from the seeded e2e DB (the live dev stack has a single event).

**Phase 1: tokens (looks nearly identical but un-hardcodes colour)**
- PR 1.1 `refactor: introduce design tokens`: `frontend/src/index.css` (`@theme`, `themes/openedx.css`, dark scheme), `frontend/index.html` body classes, `lib/theme.ts` (ramp derivation + contrast guard), token contrast unit test. Delete `.glass-*` dead CSS. Acceptance: ratios in 7.1 pass in test.
- PR 1.2 `refactor: map components to semantic tokens`: mechanical replacement of `stone-*/amber-*` classes across `components/**` with token utilities (scripted codemod, reviewed per directory). Acceptance: zero `stone-`/`amber-` in `src/`; screenshot diff confined to colour.

**Phase 2: primitives and motion**
- PR 2.1 `feat: lms-native button, input and badge`: `common/Button.tsx`, `Input.tsx`, `FormField.tsx`, `Badge.tsx`; keep prop APIs.
- PR 2.2 `feat: add alert, tabs and data table primitives`: new `common/Alert.tsx`, `Tabs.tsx`, `DataTable.tsx`, `ListRow.tsx`; rewrite `EmptyState.tsx`, `Skeleton.tsx`.
- PR 2.3 `refactor: retune motion and remove decorative effects`: `lib/motion.ts` (springs per section 8, delete stagger/cardHover/blur variants), `common/Modal.tsx` (solid scrim, y-translate, bottom sheet <640px, `useId`), `App.tsx`/`index.css` reduced-motion rule. Acceptance: no `backdrop-blur`/`backdropFilter` in `src/`; zero e2e text changes.

**Phase 3: shell and navigation**
- PR 3.1 `feat: lms-style header, course context bar and tabs`: `shell/Header.tsx`, `UserMenu.tsx`, `ManageMenu.tsx`, `context/CourseContext.tsx` (read-only use), new `shell/CourseBar.tsx`, `Breadcrumbs.tsx`. Updates e2e: `course-context.spec.ts` (nav names "Clubs Directory", "Campus Events", "My Involvement" if renamed; many specs use `getByRole("button", {name: "Manage"})`), `ui-flows.spec.ts`. Acceptance: tabs have visible labels at 375; back-to-course link present when launched from a course.

**Phase 4: lists and tables**
- PR 4.1 `feat: clubs list`: `clubs/ClubDirectory.tsx`, replace `ClubCard.tsx` usage with `ListRow`/`DataTable`, `CourseRecommendations.tsx`, `CourseSpaceSections.tsx`. e2e: "Discover Campus Clubs" (7 uses), "Failed to load student clubs", "Search clubs", "Clubs you can add", "Popular with people in your courses", "Course space", "Open space", "Leave space", "Join Club", "Joined".
- PR 4.2 `feat: events list`: `events/EventsFeed.tsx`, `EventCard.tsx`. e2e: "Campus Events & Activities" (4), "Upcoming Events/My RSVPs/Past Events" button names (become tabs: change `getByRole("button")` to `getByRole("tab")`), `RSVP to Attend`, `Check In for`.

**Phase 5: detail pages**
- PR 5.1 `feat: club profile`: `clubs/ClubProfileView.tsx` (669 lines; split into sections/tabs), `ClubProfileModal.tsx`, `ClubEditModal.tsx`. e2e: club headings (4+), "Approve request from Jane Student", "Archive".
- PR 5.2 `feat: event detail and officer controls`: `events/EventDetailView.tsx`. e2e: "Publish Event", "Rotate PIN/Token", "View Full Roster", "Download attendance (CSV)".

**Phase 6: check-in and roster**
- PR 6.1 `feat: check-in dialog with real code input`: `events/CheckInModal.tsx`. Keep `CHECKIN_PIN_LENGTH`. e2e strings: "Attendance Check-In", "Successfully checked in! Attendance recorded.", "Invalid check-in PIN.", "PIN Retry Drill".
- PR 6.2 `feat: roster and attendance table`: `events/OfficerRosterModal.tsx`, `clubs/CourseAttendancePanel.tsx`. e2e: attendance export spec.

**Phase 7: my activity**
- PR 7.1 `feat: my activity page`: `involvement/MyInvolvementView.tsx`, `YourCoursesSection.tsx`. e2e: "My Campus Involvement", "Your courses", "Count me in course recommendations", "Course data Engage holds", "Subscribe to Calendar".

**Phase 8: forms, login, errors**
- PR 8.1 `feat: create forms`: `manage/CreateClubPage.tsx`, `CreateEventPage.tsx`, `ManageGuards.tsx`. e2e labels ("Club", "Title", "Starts", "Ends", "Web address", "Club name", "Create event", "Create club", "New event", "New club"): **keep label text unchanged**.
- PR 8.2 `feat: login, 404 and forbidden`: `auth/LoginPage.tsx`, `common/NotFoundPage.tsx`, `ForbiddenPage.tsx`, `ErrorBoundary.tsx`, `deeplink/DeepLinkPicker.tsx` ("This selection has expired", "Team Blue"). e2e: login button regexes (24 uses of `/Log in with Campus edX/i`): **decide copy once and sed-update specs in the same PR**; persona switcher ("Sign In as Learner/Officer") unchanged.

**Phase 9: theming from configuration**
- PR 9.1 `feat: brand settings in the tutor plugin`: `tutor-plugin/tutorengage/plugin.py` (new CONFIG_DEFAULTS), tests in `tutor-plugin/tests/test_rendering.py`.
- PR 9.2 `feat: theme endpoint and runtime branding`: service settings + `GET /api/theme/` (+ `make frontend-api-types` regenerate), `frontend/src/lib/theme.ts`. Tests in `service/tests/`. Acceptance: invalid colour falls back with logged warning; logo has `alt`.
- PR 9.3 `feat: light and dark toggle`: `UserMenu.tsx`, `lib/theme.ts`.

**Phase 10: polish and optional continuity**
- PR 10.1 `refactor: remove leftovers`: delete unused motion exports, `lucide` icons only where meaningful (drop decorative icon-in-tile), run impeccable `critique` and `audit`, update `lti-openedx-iframe.spec.ts` fixture colours/layout to observed Indigo values (navbar white + shadow, not `#00262b`).
- PR 10.2 (optional) shared-element club row to profile transition.

### Visual regression approach
Playwright `toHaveScreenshot` on the seeded e2e DB with: fixed clock (`page.clock`), fixed time zone, `animations: "disabled"`, masked dynamic regions (PIN, timestamps), viewports 375x812 and 1280x900, `colorScheme` light and dark, Chromium only. Baselines updated deliberately per phase PR (the PR description explains each diff). A manual side-by-side with the Open edX learner dashboard and course home screenshots (Appendix A) is the Phase 3 acceptance check.

### Keeping e2e/axe green
Keep `data-testid`s (`user-menu`) and ARIA names stable; when copy changes, change test strings in the same PR using the lists above; prefer role-based queries; run `ui-flows.spec.ts` axe checks for every new screen; do not rely on visual text in new tests when a role/name suffices.

---

## 16. Risks and open questions for the owner

Risks
1. Copy renames touch about 60 e2e assertions; mitigate by bundling test edits with each PR (lists above).
2. A hex ramp generated from an arbitrary institution colour can fail contrast; the theme guard auto-corrects `--on-primary` and warns, but light brand colours (yellow) may need a darker `--link`.
3. Token values taken from the Indigo install can drift when the institution customises Indigo; Engage must not pretend to track it unless Phase 9 reads the same configuration.
4. Replacing cards with tables reduces "friendliness" for students; mitigate with generous row height and a compact list layout on mobile.
5. Indigo dark mode values were not verified; dark theme is provisional.
6. Visual regression on a seeded DB can be flaky around dates; fix the clock.

Open questions
- O1. Is Engage mostly launched in a **new window** (as observed here, `document_target=window`) or embedded in an iframe on the target deployments? This decides how prominent the course/LMS context bar must be.
- O2. Should the default theme literally copy Indigo navy (`#15376d`) or the older Open edX default? Recommendation: Indigo, with `ENGAGE_BRAND_PRIMARY_COLOR` overriding.
- O3. Naming: "Clubs / Events / My activity" vs the existing "Clubs Directory / Campus Events / My Involvement"? Affects specs.
- O4. Do clubs have logos/cover images in real data? If yes keep a compact media-list row; if not, text rows only.
- O5. Do you want a dark-mode toggle, or follow the OS/LMS only?
- O6. Confirm the AGPL/Apache/GPL licensing stance for vendoring brand-openedx token values (AGPL on GitHub vs GPL-3.0-or-later on npm).
- O7. Moodle and Canvas themes: who verifies their brand hexes and fonts (items marked [U])?

Owner decisions (2026-11-03)
- O1. New window. Launches always open a new top-level tab (settled product decision); the course context bar stays compact.
- O2. Indigo navy `#15376d` is the default primary; `ENGAGE_BRAND_PRIMARY_COLOR` overrides it.
- O3. Navigation names: "Clubs / Events / My activity".
- O4. `Organization.logo_url` and `cover_image_url` exist but are optional; use a compact media row when a logo is set, text-only rows otherwise.
- O5. Dark mode follows the OS only; no toggle.
- O6. Re-state brand-openedx values by hand in Engage's own tokens with an attribution comment; do not vendor or install brand-openedx.
- O7. Deferred: Moodle and Canvas themes stay provisional and marked [U] until verified against a real install.

---

## Appendix A: screenshot evidence
All in `/private/tmp/claude-501/-Users-danyal-Developer-edly-engage/d904a9bd-3e9f-4c07-b24f-4318fe67fdec/scratchpad/ui-audit/` (scratchpad, not committed; regenerate with the scripts `lms.mjs`, `eng.mjs`, `more.mjs`, `css.mjs` in the same folder).

Open edX (learner1): `lms-login-d.png`, `lms-login-m.png`, `lms-dashboard-d.png`, `lms-dashboard-m.png`, `lms-course-d.png`, `lms-course-m.png`, `lms-unit-engage-d.png`, `lms-unit-engage-m.png` (the Engage unit shows "View resource in a new window").
Engage (admin; d = 1280 light, m = 375 light, dd = 1280 dark): `eng-login-{d,m,dd}.png`, `eng-clubs-{d,m,dd}.png`, `eng-club-{d,m,dd}.png`, `eng-events-{d,m,dd}.png` (empty), `eng-events-MyRSVPs-{d,m}.png`, `eng-events-PastEvents-{d,m}.png` (empty), `eng-me-{d,m,dd}.png`, `eng-manage-{d,m,dd}.png`, `eng-newclub-{d,m,dd}.png`, `eng-newevent-{d,m,dd}.png`, `eng-usermenu-{d,m,dd}.png`.
Event screens (`ev.mjs`): `eng-events-rsvps-{d,m,dd}.png`, `eng-event-{d,m,dd}.png`, `eng-checkin-{d,m,dd}.png`, `eng-roster-{d,m,dd}.png`. Not captured: LMS dark mode (Indigo toggle click failed, so Indigo dark values stay [U]). `eng-manage-*`/`eng-usermenu-*` exist but menu contents were assessed from `ManageMenu.tsx`/`UserMenu.tsx` and were not individually reviewed. `ev.mjs` re-measured visible LMS type; the first `css.mjs` h1 sample was a 1px hidden element and is superseded. Link colour `#006daa` is confirmed by the `--pgn-color-link-base` token (the sampled anchor was a hidden skip link).

## Appendix B: sources
- Paragon repo: https://github.com/openedx/paragon ; docs https://paragon-openedx.netlify.app/ ; colours https://paragon-openedx.netlify.app/foundations/colors ; tokens https://paragon-openedx.netlify.app/foundations/design-tokens/ ; typography https://paragon-openedx.netlify.app/foundations/typography/
- npm registry (queried via `https://registry.npmjs.org/<pkg>/latest`): `@openedx/paragon` 23.23.2, `@openedx/brand-openedx` 2.0.5, `@instructure/ui` 11.7.10, `@instructure/ui-themes`, `@instructure/canvas-theme`, `style-dictionary` 5.7.1
- brand-openedx: https://github.com/openedx/brand-openedx
- Tutor Indigo: https://github.com/overhangio/tutor-indigo
- Instructure UI: https://github.com/instructure/instructure-ui ; https://instructure.design/ (JS app, no content retrieved) ; colour primitives https://raw.githubusercontent.com/instructure/instructure-ui/master/packages/ui-themes/src/legacySharedThemeTokens/colors/primitives.ts
- Moodle: https://design.moodle.com/ (formerly https://componentlibrary.moodle.com/, 301) ; source `public/theme/boost/scss/preset/default.scss` in https://github.com/moodle/moodle
- WCAG 2.2: https://www.w3.org/TR/WCAG22/
- Anthropic skills: https://github.com/anthropics/skills ; https://github.com/anthropics/skills/tree/main/skills/frontend-design ; https://raw.githubusercontent.com/anthropics/skills/main/skills/frontend-design/SKILL.md
- In-repo: `AGENTS.md`, `skills/impeccable/SKILL.md`, `skills/impeccable/reference/craft-floor.md`, `skills/impeccable/reference/mode-operate.md`, `frontend/src/index.css`, `frontend/src/lib/motion.ts`, `frontend/src/components/**`, `tutor-plugin/tutorengage/plugin.py`, `service/src/engage/lti/models.py`, `LICENSE`
