# Feature Specification: UI/UX Audit & Visual Polish — Round 2 (`tutor-booking`)

**Follow-up to:** [#370 — UI/UX Audit & Visual Polish](https://github.com/sasan-hsn/tutor-booking/issues/370)  
**Audit Method:** Full codebase inspection (`main` at `51c62ec`) + live browser walkthrough on Desktop (`1440×900`) and Mobile (`390×844`) across Guest, Student (empty `demo_student_alice` and populated `sasan`), and Teacher (`mary`) sessions.

---

## Problem Statement

While Round 1 (`#371`–`#380` / PRs `#381`–`#390`) resolved foundational layout, navigation, booking, crypto unblur, and visual guide issues, Round 2 auditing uncovered remaining high-friction UX gaps, visual polish inconsistencies, mobile breakages, and unshipped Round 1 modal polish:

1. **Macro Design, Contrast & Theme Readiness:** `--accent-amber` (`#DB8A52`) with white text fails WCAG contrast (~2.6:1) and becomes illegible when disabled; CSS mixes Warm Cream (`#FDFBF7`) with Cool Slate (`#F8FAFC`) and non-brand colors (`#4ed2b7`, `#818cf8`, `#2FA84F`); legacy token `--primary-blue` (actually Sage Green) and hardcoded `rgba(79, 122, 98, ...)` block future teacher-selectable themes ("Shopify for Teachers"). Page headings (`h1` vs `h2`) and `tabular-nums` usage are inconsistent.
2. **Global Mobile Shell & Form Controls:** Student `.dashboard-topbar` overflows `375px` mobile viewports by `+28.8px` across all authenticated pages; `.dashboard-topbar` (`76.19px`) + `.dashboard-content` top padding (`32px`/`24px`) pushes content down `~108px`; `<select class="form-select">` renders a `62px`-tall double-indicator box in Chromium 152 across Signup, Settings, Booking, Packages, and Schedule; `.btn-outline-primary` (`border-radius: var(--radius-full)`) distorts `.btn-group` (`All / Active`); Testimonials `<` arrow overlaps text on Desktop and Offcanvas auth CTAs touch with `0px` gap on Mobile.
3. **Unshipped PR-05 Polish, Settings Auto-Scroll & Deactivation Copy:** `_topup_modal.html` and `_checkout_modal.html` still retain outdated `"coming soon"` copy, missing `"Copy amount"`/1-2-3 labels, `"Complete Checkout"` on wallet-covered single lessons, and unconditional `"package activates automatically"` copy. `StyledPasswordChangeForm` inherits Django's `autofocus=True` on `old_password`, auto-scrolling Student and Teacher Settings `427px–769px` down to the Security card on page load. `get_deactivation_blockers` leaks raw internal strings (`wallet #4`, duplicate settled balance text).
4. **Dashboard Clutter, Missing Pending Requests & Modal Polish:** Student Dashboard `.lessons-actions` column slices the first Upcoming card in half on mobile; `< >` arrows overlap card dates/avatars; students have zero visibility of `PENDING` lesson requests; `Regular Lesson` badges and separated duration pills create uneven vertical card alignment; Past Lessons compete visually with `Join Lesson`; `#lessonDetailModal` uses warning-orange boxes for calm informational notices, omits viewer timezone, prints `)(` nested parens on packages, shows 3rd-person `Dispute Resolved` copy (ignoring package-credit vs. wallet refunds), and uses rigid `1 2 3 4 5` review boxes. On Teacher Dashboard, `Lesson Requests`/`Pending Reviews` wrap to 2 lines with clipped badges on mobile, and `Scheduling & Availability` sits below Past Lessons.
5. **Calendars (Student Mobile Clipping & Filter Polish):** Student Calendar forces `min-width: 560px` on mobile, clipping `Thu`–`Sat` off-screen; Desktop wastes 3 header rows via `position: absolute`; cells repeat `Maryam Feiz` and omit `Live Now`; `Pending` and `Expired` dots are near-identical orange hues; `"Disputing"` reads awkwardly; Teacher Calendar overlapping events clip `"11:00 - 11:5"`, availability background tint has near-zero contrast, and search placeholder truncates.
6. **Chat Framing, Missing Teacher Photo & Notification Precision:** `/messages/` sits inside double padded boxes (and causes dual scrollbars on Teacher Inbox); `counterpart.profile_picture` fails on `User` so teacher/student photos never appear in chat headers; `Join Lesson` is green (`btn-success`) instead of brand orange; `Next Lesson` wraps into 4+ lines on mobile; `.chat-system-event-pill` boxes clip at the top and use browser timezone on WebSocket updates; `{{ site_name }}` is undefined in `<title>` (`"Messages – "`) and `<main>` is nested inside `<main>`; booking notifications omit lesson date/time and Teacher Notification dropdown clips relative timestamps via an internal horizontal scrollbar.
7. **Teacher Availability & Weekly Overrides Ergonomics:** The 24h 7-column grid uses jarring `#4ed2b7` teal, lacks click hints/block time labels, breaks header labels on mobile (`9 Wed`), and requires tedious day-by-day drill-down with `alert()`/`confirm()`. `WeeklyOverride.is_available=False` (full-day off) is already supported by `WeeklyOverride.clean()` and `get_availability_windows()`, but `teacher_weekly_override` / `_add` views hardcode `is_available=True`.

---

## Locked Architecture & Product Guardrails

- **Monolith Stack:** Django 6.0 server-rendered templates + Bootstrap 5 + single Vanilla CSS file (`static/css/style.css` for `ResilientManifestStaticFilesStorage`) + Vanilla ES6 JS. No SPA frameworks or CSS preprocessors.
- **Zero Financial / State-Machine Structural Changes:** Do not alter wallet ledger invariants, booking state machine transitions, or FEFO `StudentPackage` consumption/clawback rules.
- **Locked IA Decisions:**
  1. Keep `My Packages` and `Wallet` separate in Student sidebar and dropdowns.
  2. Keep `Settings` at the bottom of both Student and Teacher sidebars (7 items each).
  3. **Preserve horizontal scrollable lesson card rows** for `Upcoming Lessons` and `Past Lessons` on both Student and Teacher dashboards.
- **Domain Vocabulary:** Adhere to `GLOSSARY.md`.

---

## Technical Design

### 1. Design System v2 Tokens, Theme Presets & Global UI Fixes (`PR-R2-01`)
- **2-Tier Semantic CSS Tokens + `[data-theme]` Presets (`static/css/style.css`):**
  - Introduce semantic tokens: `--brand-primary`, `--brand-primary-rgb`, `--brand-primary-hover`, `--brand-primary-soft`, `--brand-primary-border`, `--brand-accent` (`#BF5631` for WCAG AA ≥ 4.5:1 contrast with `#FFFFFF`, `4.57:1`), `--brand-accent-hover` (`#A94827`), `--brand-accent-soft`, `--bg-canvas` (`#FDFBF7`), `--bg-surface` (`#FFFFFF`), `--bg-subtle` (`#F6F3EC`), `--border-default` (`#E6DFD3`), `--text-main`, `--text-muted`.
  - Keep invariant status tokens (`--status-success`, `--status-warning`, `--status-danger`, `--status-info`, `--status-live`) decoupled from theme presets.
  - Retain backward-compatible aliases (`--primary-blue: var(--brand-primary)`, `--sage-primary: var(--brand-primary)`, `--accent-amber: #DB8A52`, etc.) and use `color-mix(in srgb, var(--brand-primary) ...%, transparent)` instead of hardcoded `rgba(79, 122, 98, ...)`.
  - Add 4 lightweight theme scopes (`[data-theme="sage"]` default, `[data-theme="ocean"]`, `[data-theme="plum"]`, `[data-theme="charcoal"]`) ready for future `TeacherProfile.theme_slug` binding.
- **Global Typography & Numeric Alignment:**
  - Standardize dashboard page titles on consistent scale (`h1.page-title` / normalized `h1`–`h2` sizing) and section headers (`h2.section-heading`) without breaking semantic heading order.
  - Apply `font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1;` globally to lesson times, calendar times/badges, package credits/prices, booking slots, and finance figures.
- **Dashboard Shell & Topbar (`templates/dashboard_base.html`, `static/css/style.css`):**
  - Slim `.dashboard-topbar` height to ~`56–60px` (`padding: 0.5rem 1.25rem` desktop, `0.45rem 0.75rem` mobile) and tighten `.dashboard-content` top padding (`1.25rem 1.5rem` desktop, `1rem` mobile).
  - Fix mobile Student topbar `+28.8px` horizontal overflow (`< 576px`): tighten icon spacing (`gap-1` / `gap-2`), compact `.navbar-wallet-badge`, and hide `#navbarWalletTopupBtn` (`+`) below `420px` (tapping the balance pill already navigates to `/wallet/`).
- **Global Form & Component Bug Fixes:**
  - Fix Chromium 152 double dropdown indicator (`▼` + Bootstrap chevron) and `62px` height on `select.form-select` (`-webkit-appearance: none; appearance: none;`, picker-icon reset, clean line-height/min-height).
  - Scope `.btn-outline-primary` pill border-radius so `.btn-group .btn-outline-primary` respects Bootstrap's grouped button corners (fixing `All / Active` in Student Management).
  - Make `.sage-pill-tabs` equal-width segments (`flex: 1; justify-content: center`) on `< 576px`.
  - Fix `#testimonials` left/right scroll arrows overlapping card text on desktop (`padding-inline` or header arrows) and add `gap-2` + distinct solid `Sign up` vs. outline `Log in` hierarchy in `#landingNavOffcanvas` (`templates/landing_base.html`).
  - Improve `_terms_acceptance_modal.html` disabled `Accept & Continue` contrast (neutral slate disabled style instead of washed-out peach) and breathing room above the modal footer divider.

### 2. Unshipped PR-05 Polish, Settings Auto-Scroll & Deactivation UX (`PR-R2-02`)
- **Settings Auto-Scroll Fix (`accounts/forms.py`, `accounts/tests/`, `portfolio/tests/`):**
  - Strip `"autofocus"` in `StyledPasswordChangeForm.__init__` (`field.widget.attrs.pop("autofocus", None)`) so neither Student Settings (`/accounts/settings/`) nor Teacher Settings (`/teacher/settings/account/`) jumps down to `#id_old_password` on load. Add regression tests asserting `autofocus` is absent in both rendered pages.
- **Student-Friendly Deactivation Blockers (`accounts/services.py`, `templates/accounts/profile_settings.html`):**
  - Keep `get_deactivation_blockers` accurate for backend/service callers, or map wallet balance blockers cleanly without leaking internal IDs (`wallet #4`) or duplicating `available_balance` + `settled_balance` into two nearly identical bullets. Render plain-English guidance (e.g., *"Your wallet still has $125.00 available. Please request a refund or use your remaining balance in Wallet before deactivating."*) with a direct link to `wallet:student_wallet`.
- **Complete Unshipped PR-05 Modal & Checkout Polish (`_topup_modal.html`, `_checkout_modal.html`, `static/js/package_checkout.js`, `static/js/student_wallet.js`):**
  - `_topup_modal.html`: Replace `"More payment methods & lesson packages coming soon"` with `"Don't use USDT? Message your teacher to add balance directly."` linking to `chat:inbox`; add concise `1. Confirm network`, `2. Send exact amount`, `3. Verify transfer` step labels in Step 2; label the amount copy button `Copy amount`.
  - `_checkout_modal.html` & `package_checkout.js`: Use heading **`Ready to Book`** (instead of `Complete Checkout`) when `wallet_covers_full` is true for Single-Lesson checkout; make the `$20.00` tip copy conditional (`single` vs. `package`); add partial-checkout balance application note (*"Your available wallet balance ($X.XX) will be applied automatically once the transfer confirms."*); clean up `Package Activated!` success state by hiding the redundant modal header title and bottom `Close` button when `Book a Lesson` / `My Packages` are displayed.

### 3. Unified Dashboards, Pending Requests Strip & Shared Modals (`PR-R2-03`)
- **Student Dashboard (`booking/views.py`, `templates/booking/student_dashboard.html`, `templates/partials/_pending_requests_strip.html`):**
  - Remove `.lessons-actions` side column (`+ Book Now` / `Calendar`) so Upcoming cards span 100% width on desktop & mobile. Add a single primary `+ Book a Lesson` CTA in the `Upcoming Lessons` header.
  - Move `< >` scroll arrows into the right side of section headers (`[ < ] [ > ]`) and hide them via `initLessonCardsScroll()` in `static/js/main.js` when `scrollWidth <= clientWidth && !hasNext`.
  - Add a conditional **Pending Requests** strip directly above `Upcoming Lessons` (rendered only when `pending_bookings` exists): compact cards/rows showing date, time + timezone, teacher name, soft amber `Awaiting Confirmation` badge, brief hold note (`Funds/credit reserved`), click-to-open `#lessonDetailModal`, and inline/modal-confirmed `Cancel Request` action (no `window.confirm()`).
  - **Empty State:** Hide `Past Lessons` completely when `past_bookings` is empty (note: `awaiting resolution`, `disputing`, and `resolved` are already in `past_bookings`), and turn `Upcoming Lessons` empty state (when no upcoming and no pending) into a warm welcome card with `Book Your First Lesson →` and a link to `/guide/`.
- **Shared Lesson Cards (`_lesson_card_items.html`, `_past_lesson_card_items.html`, `static/js/main.js`):**
  - Remove the redundant `Regular Lesson` badge from visible card UI while retaining `data-lesson-type="{{ booking.get_lesson_type_display }}"` on `.lesson-card` for JS/test compatibility (`updateLessonJoinWindows()` must only restore non-Regular badges when transitioning).
  - Merge duration inline with time (`11:00 – 11:50 · 50 min`) and align card bodies consistently (`align-items: flex-start` + `flex: 1`) so 1-badge and 2-badge cards align horizontally across every row.
  - Differentiate `Past Lessons` cleanly: calmer `--bg-subtle` surface, subtle `Lesson Note` icon indicator when `booking.completion_note` exists, and secondary outline `★ Leave Review` button so `Join Lesson` + `● Live Now` remains the sole solid orange CTA.
- **Teacher Dashboard (`templates/booking/teacher_dashboard.html`):**
  - **Teacher Tools Decision:** Currently `.teacher-tools-section` at the bottom of `teacher_dashboard.html` contains **only** the `Scheduling & Availability` card (`#scheduleModal`). Move `Availability` (`<button type="button" data-bs-toggle="modal" data-bs-target="#scheduleModal">`) into the top header action cluster alongside `Lesson Requests` and `Pending Reviews`, keep single-line mobile-safe button layout with unclipped `.badge-count`, preserve the horizontal scrollable `Upcoming Lessons` and `Past Lessons` rows, and **remove the redundant bottom `.teacher-tools-section`** completely.
- **Shared `#lessonDetailModal` & Leave Review (`_lesson_detail_modal.html`, `booking/views.py`, `static/js/main.js`):**
  - Replace text `Message` button in header with circular `36×36` icon button (`title="Message teacher"` / `"Message student"`).
  - Split `.lesson-detail-notice` into semantic modifiers (`notice-neutral` for `"Meeting link accessible 10 minutes before lesson"`, `notice-warning` for missing link / awaiting / dispute open, `notice-success` for `resolved`).
  - Append viewer timezone (`({{ viewer_timezone }})`) to `date_time_label` in both `lesson_detail` and `lesson_detail_student`, and remove nested parens on package price (`{{ booking.student_package.title }} · {{ booking.duration_display }} · ${{ booking.held_amount|floatformat:2 }} value`).
  - Move `Cancel Lesson` / `Request Cancellation` / `Open Dispute` into `.modal-footer`.
  - Fix `Dispute Resolved` copy for students to warm 2nd-person and funding-source-aware: *"Resolved in your favor — 1 credit has been returned to your package."* when `booking.student_package` is set, or *"Resolved in your favor — ${{ booking.price|floatformat:2 }} has been returned to your Available Balance."* for wallet holds.
  - Replace `1 2 3 4 5` numeric boxes in `#reviewForm` with 5 accessible interactive stars (`★` with hover/checked state + live feedback label `1/5 · Poor` … `5/5 · Excellent!`) and remove heavy shadow on `Submit Review`.
  - Replace jarring `window.alert()` / `window.confirm()` calls in `initLessonDetailModalManager` and `initLessonRequestsManager` with inline modal confirmations and `#notificationToastContainer` error toasts.

### 4. Student Calendar Redesign & Teacher Calendar Polish (`PR-R2-04`)
- **Student Calendar (`templates/booking/student_calendar.html`, `templates/partials/_calendar_grid.html`, `booking/services.py`, `static/js/main.js`):**
  - Consolidate the 3-row header (`Calendar`, floating `Display`, `< December 2026 >`) into a single aligned toolbar row (`Calendar` + TZ pill left, `< Month Year >` + `Today` center, `Display ▾` right).
  - Highlight active `Live Now` lessons (`is_live`) directly in calendar cells (`data-is-live="true"` + pulsing dot + `Live` tag).
  - Omit repetitive teacher name on cells when single-teacher (`show_teacher_name` context flag defaulting to `False` while single-tenant, future-proof for multi-teacher), displaying `11:00 · 50m` cleanly.
  - **Mobile (`< 768px`):** Replace horizontal-scrolling `560px` grid with a compact 2-row header + full-width 7-column month grid showing day numbers and colored status dots (`●`) + a **Selected-Day Agenda** card list below (auto-selecting `today` or first lesson day in month, clicking any event opens `#lessonDetailModal`).
- **Filter & Teacher Calendar Consistency (`student_calendar.html`, `teacher_calendar.html`, `static/css/style.css`):**
  - Differentiate `Pending` (amber `#D97706`) from `Expired` (muted gray `#94A3B8`), rename `"Disputing"` UI label to **`In Dispute`** (leaving `Booking.Status.DISPUTING` unchanged in backend), and apply `accent-color: var(--brand-primary)` to filter checkboxes.
  - On `teacher_calendar.html`: increase `.fc-availability-bg` contrast so open slots are visibly distinct from white grid cells, fix overlapping event text truncation (`"11:00 - 11:5"`) by tightening `.fc-booking-event` time/title formatting (`slotEventOverlap: false` / concise `HH:MM` + `text-overflow: ellipsis` on title rather than clipping time), and shorten the `"Search name, username, or email..."` placeholder to `"Search students..."` so it never truncates.

### 5. Full-Viewport Chat, Quick Message Popover & Rich Notifications (`PR-R2-05`)
- **Full-Viewport Framing & Accessibility (`templates/dashboard_base.html`, `templates/chat/inbox.html`, `templates/chat/conversation_detail.html`, `static/css/style.css`):**
  - Add `.dashboard-content--flush` on chat views so `.chat-split-layout` / `.chat-container` fill `calc(100vh - var(--topbar-height))` cleanly with no outer cream margins, nested card shadows, or dual page scrollbars.
  - Fix missing `{{ site_name }}` in `<title>` (`"Messages – English with ..."`), replace inner `<main class="chat-split-main">` with `<section>` (fixing nested `<main>` landmarks), and remove the double focus border on `#chatInput`.
- **Chat Header, `Next Lesson` & Inline System Dividers (`conversation_detail.html`, `static/css/style.css`):**
  - Replace broken `counterpart.profile_picture` check with `{% user_avatar counterpart 40 %}` so actual profile photos render for both Student and Teacher views.
  - Slim `Next Lesson` banner to a single clean line (wrapping gracefully on mobile without orphaned `"AM"`), standardize `Join Lesson` from `btn-success` to `.btn-accent`, drop `View in Dashboard`, and make clicking the `Next Lesson` summary open `#lessonDetailModal`.
  - Replace bulky `.chat-system-event-pill` cards with borderless centered inline dividers (`——— ✓ Lesson confirmed · Thu, Dec 10, 11:00 AM ———`), suppress outdated `"Review Request →"` links on already-resolved/past booking events, format incoming WebSocket system-event timestamps in the viewer's saved profile timezone (`user.timezone`), and use compact relative timestamps (`5d ago`, `Dec 6`) in the Teacher Inbox sidebar.
- **Topbar Quick Message Popover (`templates/dashboard_base.html`, `chat/views.py`, `chat/urls.py`, `static/js/notifications.js`):**
  - Convert `#chatInboxBtn` into a Bootstrap dropdown matching `#notificationDropdownBtn`, lazy-loading a lightweight JSON endpoint (`GET /messages/recent-popover/`) on open:
    - **Student:** Last 3–4 messages from their conversation + `Open full chat →` (no inline reply form to avoid accidental sends or lost drafts).
    - **Teacher:** Top 4–5 recent student threads with avatar, unread badge, compact timestamp (`5d ago`), and snippet + `Open Messages →`.
- **Rich Notifications (`booking/notifications.py`, `templates/dashboard_base.html`, `static/js/notifications.js`, `booking/tests/`):**
  - Include formatted lesson date & time in the recipient's local timezone (`ZoneInfo(recipient.timezone)`) inside booking notification messages (`notify_booking_requested`, `notify_booking_confirmed`, `notify_booking_declined`, `notify_cancellation_requested`, `notify_booking_cancelled`, `notify_booking_expired`, `notify_lesson_reminder_24h_student`), updating exact-string tests in `test_notifications.py` & `test_realtime_notifications.py`.
  - Fix internal horizontal scrollbar in `#notificationDropdownMenu` (`min-width: 0` / wrapping compact relative timestamps like `3d ago`), and hide `#markAllReadBtn` (`d-none`) when unread count is `0`.

### 6. Teacher Availability & Weekly Overrides Glass Redesign (`PR-R2-06`)
- **Verification of `WeeklyOverride.is_available=False` in Slot Generation:**
  - Confirmed in [`booking/services.py`](file:///f:/projects/tutor-booking/booking/services.py#L142-L146) (`get_availability_windows`), [`get_available_start_times`](file:///f:/projects/tutor-booking/booking/services.py#L156-L218), and [`booking/tests/test_services.py`](file:///f:/projects/tutor-booking/booking/tests/test_services.py#L130): `get_availability_windows()` already returns `[]` whenever any `WeeklyOverride` for `date_val` has `is_available=False`. Because both `get_week_data()` (student UI slots) and `create_booking_with_hold()` (`book_slot` validation) derive slots exclusively from `get_available_start_times()`, **whole-day blocking already works end-to-end without touching slot generation or booking state-machine logic**.
  - The gap is strictly in `booking/views.py`: `teacher_weekly_override` (line 947) filters `is_available=True`, and `teacher_weekly_override_add` (line 1000) hardcodes `is_available=True`.
- **Regular Schedule Redesign (`templates/booking/teacher_dashboard.html`, `static/js/main.js`, `static/css/style.css`):**
  - Replace the 24h 7-column timetable matrix with a **Cal.com-style Horizontal Glass Row layout** (`Mon`–`Sun` rows):
    - Each row has a semantic `<button>`/`<input type="checkbox">` `Available / Day Off` switch, inline editable time-range chips/pickers (`09:00` – `17:00`), `+ Add hours` & `×` delete controls directly in-row, and a `Copy to...` popover (apply to `Weekdays` or selected days).
    - Stacks cleanly on mobile (`390×844`) with accessible labels, Glassmorphism surfaces (`--brand-primary-soft` / subtle blur), and zero `#4ed2b7` / `#818cf8` legacy colors.
- **Weekly Overrides Redesign (`booking/views.py`, `templates/booking/teacher_dashboard.html`, `static/js/main.js`):**
  - Update `teacher_weekly_override` to return both `is_available=True` custom intervals and `is_available=False` full-day blocks across an upcoming overrides feed (`upcoming_overrides`).
  - Update `teacher_weekly_override_add` to accept `date` (or `start_date` + optional `end_date` range, expanding safely per day inside a transaction), `is_available` (`true`/`false`), and optional `replace_existing=true` when switching a date to full-day off so `WeeklyOverride.clean()` invariants remain untouched.
  - UI: Clean date / date-range picker + clear radio options (`Unavailable all day` vs. `Custom hours`) + chronological **Upcoming Overrides** list with one-click delete and inline/toast feedback (replacing `alert()`/`confirm()`).

### 7. Multi-Pack Booking Badge, Browse Packages Modal & Teacher Tables/Settings Polish (`PR-R2-07`)
- **Multi-Pack Booking Option Summary (`booking/views.py`, `booking/services.py`):**
  - On `/dashboard/student/booking/`, when a student holds multiple active packages for the same duration (e.g., `sasan` with `2 + 9 = 11` 50-min credits), aggregate total available credits across all active packages in the option badge (e.g., `11 credits left · 2 packs`) instead of showing only the first package's `2 credits left`.
- **`Browse Lesson Packages` Modal Cleanup (`templates/packages/student_packages.html`, `templates/portfolio/partials/_rates_tab_pane.html`):**
  - Support hiding/separating the `1 Lesson` pay-as-you-go card when rendering inside `#browsePackagesModal` (since students opening `Browse Packages` want package deals, with a compact `"Looking for a single lesson? Book 1 lesson →"` footer link), and prevent single-word widow wrapping (`min`) on mobile cards.
- **Dynamic `brand_title` Context Processor (`portfolio/context_processors.py`, `landing_base.html`, `dashboard_base.html`):**
  - Expose `brand_title` (computing `f"English with {teacher.display_name}"` when `teacher` exists, else `"Tutor Booking"`) globally so future "Shopify for Teachers" branding customizations live in one place instead of 8 template blocks.
- **Teacher Tables, Finance & Settings Polish (`teacher_settings_header.html`, `teacher_student_management.html`, `teacher_packages.html`, `teacher_finance.html`, `student_packages.html`):**
  - Add `"View Public Page ↗"` link in `_teacher_settings_header.html`.
  - Apply `|intcomma` to large USD figures in Teacher Finance (`$1,092.80`); add subtle horizontal scroll cue or clean mobile wrapping on `Student Management`, `Teacher Packages`, and `Teacher Finance` tables; persist active tab via URL query/hash on reload; improve disabled `Cancel Package` readability (muted solid border/text instead of `opacity-50`).

---

## Testing Strategy

- **Django Test Suite:** Run `venv\Scripts\python.exe manage.py test --settings=tutor_booking.settings_test --noinput` after every PR; add focused tests for `StyledPasswordChangeForm` (`autofocus` removed), plain-English deactivation blockers, `Pending Requests` dashboard queryset, `WeeklyOverride` `is_available=False` view/range support, `brand_title` context, multi-pack badge aggregation, `recent-popover` chat endpoint, and updated notification formatting assertions.
- **JavaScript Test Suite:** Run `node --test static/js/*.test.js` after every PR; add tests for `initLessonCardsScroll` header-arrow auto-hide, interactive 5-star review control, student calendar mobile day-agenda selection, `package_checkout` `"Ready to Book"` / conditional `$20` copy, chat WS timezone formatting, and Horizontal Glass Row schedule/override UI.
- **Linters:** Run `flake8 .`, `black --check .`, and `isort --check-only .` on all Python edits.
