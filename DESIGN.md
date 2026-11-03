# Design system

Neutral, flat, readable. Presets change a short whitelist of tokens; components never change per
LMS. Rationale and evidence: `docs/UI_REVAMP_PLAN.md` (sections 5, 7, 9, 10).

## Look and feel are independent

- **Look**: a neutral token theme plus thin LMS presets
  (`<html data-theme="neutral|openedx|moodle|canvas">`). Precedence: neutral `:root`, then preset,
  then institution override (colour and logo from configuration).
- **Feel**: Apple Fluid Interface principles from `AGENTS.md`, applied to the neutral look.
  Press feedback `whileTap` 0.97, critically damped springs (zeta 1.0, 0.35-0.40s) from
  `lib/motion.ts`, interruptible modals/sheets/menus, reduced motion honoured.

## Rules

- Only semantic tokens in components (`bg-surface`, `text-muted`, `bg-primary`, `rounded-control`).
  No `stone-*`/`amber-*`, no hex, no LMS-named tokens (`--pgn-*`, `--mds-*`, `--ic-*`).
- Flat: 4-8px radii; one elevation signal per surface (border or shadow; floating layers may use
  both).
- Underline tabs, not pill trays. Lists for student data; tables only for officer/dense data.
- One filled primary button per region; everything else outline or text.
- Banned: decorative glass/backdrop blur, gradients, hover-lift, stagger reveals, uppercase tracked
  eyebrow labels, icon-in-rounded-square branding, hero metric cards, nested cards.
- Mobile first (375px), 16px body text, 44px touch targets, 8px minimum gap, safe-area insets.
- Density: comfortable (56px rows) for students; `data-density="compact"` (44px rows) for officers.

## Recorded conflicts with the impeccable craft floor

`skills/impeccable/reference/craft-floor.md` is written for own-world pages. The brief wins here:

1. **Typeface**: craft-floor treats the platform sans as a failure; this brief pins Inter with a
   system sans fallback because Engage is an LMS companion where familiarity beats expression.
2. **Radii**: craft-floor keeps card radii at 12-16px; this brief pins 8px cards and controls
   (presets may use 4-8px) to match the three LMSs.

## Tokens (neutral light; dark follows `prefers-color-scheme`)

| Token | Value |
|---|---|
| surface / raised / subtle / tint | `#FFFFFF` / `#FFFFFF` / `#F4F6F8` / `#EAF2FB` |
| text / muted | `#1B1F24` / `#59636E` |
| border (decorative) / border-control | `#D5DAE0` / `#737B85` |
| primary / hover / on-primary | `#1D5FA6` / `#164A84` / `#FFFFFF` |
| link | `#0B5CAD` |
| success text on bg | `#0F6B43` on `#E6F4EC` (icon/fill `#178253`) |
| danger fill; text on bg | `#B3261E`; `#A8222E` on `#FBEAEC` |
| warning text on bg | `#7A4F00` on `#FFF4D6` |
| info text on bg | `#0B5CAD` on `#E8F1FA` |
| neutral badge text on bg | `#3F4750` on `#EEF1F4` |
| focus | 2px `#1D5FA6` ring, 2px surface offset |
| scrim | `rgba(0,0,0,.5)` |

Dark (provisional, Engage's own): surface `#1C2026`, raised `#242A31`, subtle `#262C33`, text
`#E8EAED`, muted `#A9B1BA`, control border `#7C8691`, primary `#7FB0EC` (on-primary `#0A1E38`),
link `#8CBCF0`, success `#4CC38A`, danger `#FF8A94`, warning `#F2C14E`.

### Type

Inter (variable, self-hosted), then
`system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans", Arial, sans-serif`.

| Token | Size/line | Weight |
|---|---|---|
| title | 24/32 (mobile 22/28) | 700 |
| heading | 20/28 | 600 |
| subheading | 16/24 | 600 |
| body | 16/24 | 400 |
| small | 14/20 | 400 |
| caption | 12/16 | 400 (timestamps only) |

### Shape, spacing, motion

Space 4/8/12/16/24/32/48; radius control 8px, card 8px, badge 4px; shadow-1
`0 1px 2px rgba(0,0,0,.08)`, shadow-2 `0 4px 12px rgba(0,0,0,.15)`; control height 40px (44px on
coarse pointers and for primary actions); press 80ms, hover 120ms, menus spring 0.35s, dialogs
0.38s. Breakpoints 375 / 768 / 1024; content max width 1120.

## Presets

Whitelist: primary, primary-hover, link, surface-tint, font, radii, header, page band.

| | neutral | openedx | moodle | canvas |
|---|---|---|---|---|
| primary | `#1D5FA6` | `#15376D` | `#0F6CBF` | `#2B7ABC` |
| font | Inter | Inter | Noto Sans | Lato |
| control radius | 8px | 6px | 8px | 4px |

Everything else (status colours, text, control borders, focus, spacing, motion, structure, copy)
is shared and not overridable. Contrast is enforced by a token unit test (text 4.5:1, UI 3:1).
