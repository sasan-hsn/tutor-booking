# PR-R2-01: Design System v2 Tokens, Theme Presets, Topbar/Shell & Global UI Fixes

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#1-design-system-v2-tokens-theme-presets--global-ui-fixes-pr-r2-01)  
**Blocked by:** None (Foundation PR)

## What to Build
1. **2-Tier Semantic CSS Tokens & `[data-theme]` Presets (`static/css/style.css`):**
   - Introduce semantic tokens (`--brand-primary`, `--brand-primary-rgb`, `--brand-primary-hover`, `--brand-primary-soft`, `--brand-primary-border`, `--brand-accent: #BF5631`, `--brand-accent-hover: #A94827`, `--brand-accent-soft`, `--bg-canvas: #FDFBF7`, `--bg-surface: #FFFFFF`, `--bg-subtle: #F6F3EC`, `--border-default: #E6DFD3`, `--text-main`, `--text-muted`) plus invariant status tokens (`--status-success`, `--status-warning`, `--status-danger`, `--status-info`, `--status-live`).
   - Keep legacy aliases (`--primary-blue`, `--sage-primary`, `--accent-amber`, etc.) mapped cleanly and migrate hardcoded `rgba(79, 122, 98, ...)` rules to `color-mix()` / RGB variables.
   - Add 4 lightweight `[data-theme]` presets (`sage`, `ocean`, `plum`, `charcoal`) on `<body>` ready for future `TeacherProfile.theme_slug`.
   - Unify Cool Slate grays (`#F8FAFC`, `#E5E7EB`) with Warm Stone neutrals and deepen `--brand-accent` to achieve WCAG AA ≥ 4.5:1 contrast with `#FFFFFF`.
2. **Global Numeric Alignment & Heading Scale (`static/css/style.css`, dashboard templates):**
   - Apply `font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1;` globally to lesson times, calendar times/badges, package credits/prices, booking slots, and finance figures.
   - Standardize dashboard page titles (`h1` vs `h2`) and section heading scale across Student and Teacher panels.
3. **Dashboard Topbar & Mobile Overflow Fix (`templates/dashboard_base.html`, `templates/partials/_navbar_wallet_badge.html`, `static/css/style.css`):**
   - Tighten `.dashboard-topbar` height to ~`56–60px` (`padding: 0.5rem 1.25rem` desktop, `0.45rem 0.75rem` mobile) and `.dashboard-content` top padding (`1.25rem 1.5rem` desktop, `1rem` mobile).
   - Eliminate the `+28.8px` mobile Student topbar horizontal overflow (`< 576px`): tighten icon group gaps, compact `.navbar-wallet-badge`, and hide `#navbarWalletTopupBtn` (`+`) below `420px` (tapping the balance pill already opens Wallet).
4. **Global Form, Button & Public Layout Fixes (`static/css/style.css`, `templates/landing_base.html`, `templates/portfolio/home.html`, `templates/partials/_terms_acceptance_modal.html`):**
   - Fix Chromium 152 double dropdown triangle (`▼` + Bootstrap chevron) and `62px` height on `select.form-select`.
   - Scope `.btn-outline-primary` pill radius so `.btn-group .btn-outline-primary` (`All / Active` in Student Management) renders uniform grouped corners.
   - Make `.sage-pill-tabs` render equal-width segments (`flex: 1; justify-content: center`) below `576px`.
   - Fix `#testimonials` left/right scroll arrow text overlap on desktop and add `gap-2` + solid `Sign up` vs. outline `Log in` hierarchy in `#landingNavOffcanvas` on mobile.
   - Fix disabled `Accept & Continue` contrast and checkbox spacing in `_terms_acceptance_modal.html`.

## Exact Files
- `static/css/style.css`
- `templates/base.html`
- `templates/dashboard_base.html`
- `templates/landing_base.html`
- `templates/partials/_navbar_wallet_badge.html`
- `templates/partials/_terms_acceptance_modal.html`
- `templates/portfolio/home.html`

## Acceptance Criteria
- [ ] `:root` exposes semantic tokens, invariant status tokens, legacy aliases, and `[data-theme]` presets (`sage`, `ocean`, `plum`, `charcoal`).
- [ ] `.btn-accent` passes WCAG AA contrast (≥ 4.5:1) with `#FFFFFF`; disabled `#acceptTermsContinueBtn` is clearly legible.
- [ ] Zero horizontal page overflow (`scrollWidth <= innerWidth`) on all authenticated Student & Teacher pages at `390×844`.
- [ ] `.dashboard-topbar` height is ~`56–60px` and content sits cleanly higher above the fold.
- [ ] All `<select class="form-select">` controls (Signup, Settings, Booking, Packages, Schedule) render a single chevron and standard ~`38px` height in Chromium.
- [ ] `.btn-group` (`All / Active`) and `.sage-pill-tabs` render cleanly without asymmetric corners or half-empty mobile tracks.
- [ ] Landing `#testimonials` arrows do not overlap card text, and mobile Offcanvas `Log in` / `Sign up` buttons have clear spacing and hierarchy.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput`
- JS: `node --test static/js/*.test.js`
