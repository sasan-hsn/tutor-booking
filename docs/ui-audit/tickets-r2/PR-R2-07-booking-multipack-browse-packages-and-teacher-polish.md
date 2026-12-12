# PR-R2-07: Multi-Pack Booking Badge, Browse Packages Modal & Teacher Tables/Settings Polish

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#7-multi-pack-booking-badge-browse-packages-modal--teacher-tablessettings-polish-pr-r2-07)  
**Blocked by:** `PR-R2-01`

## What to Build
1. **Multi-Pack Credit Aggregation on Student Booking (`booking/views.py`, `booking/services.py`):**
   - When a student holds multiple active packages for the same duration (e.g. `2 + 9 = 11` 50-min credits), aggregate total available credits across all eligible packages in the lesson option badge (e.g., `11 credits left · 2 packs`) instead of showing only the first package's credit count.
2. **`Browse Lesson Packages` Modal Cleanup (`templates/packages/student_packages.html`, `templates/portfolio/partials/_rates_tab_pane.html`):**
   - Add an optional `hide_single_lesson` flag to `_rates_tab_pane.html` so `#browsePackagesModal` focuses cleanly on multi-lesson packages (with a subtle `"Looking for a single lesson? Book 1 lesson →"` link in the modal footer/header), and fix single-word widow wrapping (`min`) on mobile package cards.
3. **Dynamic `brand_title` Context Processor (`portfolio/context_processors.py`, `templates/landing_base.html`, `templates/dashboard_base.html`):**
   - Expose `brand_title` (`f"English with {teacher.display_name}"` when a teacher exists, else `"Tutor Booking"`) from `global_teacher_context` and replace repeated hardcoded `"English with ..."` conditional blocks across `landing_base.html` and `dashboard_base.html` (preparing cleanly for future per-teacher branding).
4. **Teacher Settings, Finance & Roster Polish (`templates/portfolio/partials/_teacher_settings_header.html`, `templates/booking/teacher_student_management.html`, `templates/packages/teacher_packages.html`, `templates/payments/teacher_finance.html`, `templates/packages/student_packages.html`, `static/css/style.css`, `static/js/`):**
   - Add `"View Public Page ↗"` link in `_teacher_settings_header.html`.
   - Format large USD values in Teacher Finance with `|intcomma` (`$1,092.80`).
   - Add subtle mobile scroll-hint shadow/indicator on wide Teacher tables (`Student Management`, `Teacher Packages`, `Teacher Finance`) and persist active tab in URL query/hash for `Teacher Finance` and `Teacher Packages`.
   - Improve disabled `Cancel Package` button legibility on `student_packages.html` (`btn-outline-secondary` muted solid styling instead of low-contrast `opacity-50`).

## Exact Files
- `booking/views.py`
- `portfolio/context_processors.py`
- `portfolio/tests/test_context_and_footer.py`
- `templates/landing_base.html`
- `templates/dashboard_base.html`
- `templates/portfolio/partials/_rates_tab_pane.html`
- `templates/portfolio/partials/_teacher_settings_header.html`
- `templates/packages/student_packages.html`
- `templates/packages/teacher_packages.html`
- `templates/payments/teacher_finance.html`
- `templates/payments/partials/_finance_overview.html`
- `templates/booking/teacher_student_management.html`
- `static/css/style.css`
- `static/js/teacher_finance.js`
- `static/js/teacher_packages.js`

## Acceptance Criteria
- [ ] Students with multiple active packages of the same duration see accurate aggregated credits (`11 credits left · 2 packs`) on `/dashboard/student/booking/`.
- [ ] `#browsePackagesModal` displays package tiers cleanly without a `1 Lesson` pay-as-you-go card dominating the top of the modal, and mobile titles/subtitles wrap without single-word widows.
- [ ] `brand_title` is computed once in `global_teacher_context` and reused across `landing_base.html` and `dashboard_base.html`.
- [ ] `_teacher_settings_header.html` includes a working `View Public Page ↗` link; Teacher Finance summary amounts use `intcomma`; wide mobile tables show scroll cues; active tabs persist across reload; disabled `Cancel Package` remains readable.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput`
- JS: `node --test static/js/*.test.js`
