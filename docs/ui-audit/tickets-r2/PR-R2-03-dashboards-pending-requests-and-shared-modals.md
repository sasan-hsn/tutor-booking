# PR-R2-03: Unified Dashboards, Pending Requests Strip & Shared Lesson/Review Modals

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#3-unified-dashboards-pending-requests-strip--shared-modals-pr-r2-03)  
**Blocked by:** `PR-R2-01`

## What to Build
1. **Student Dashboard Redesign (`booking/views.py`, `templates/booking/student_dashboard.html`, `templates/partials/_pending_requests_strip.html`, `static/js/main.js`):**
   - Remove `.lessons-actions` left column (`+ Book Now` / `Calendar`) so Upcoming cards span 100% width on desktop & mobile (fixing card slicing on `390×844`). Add a single primary `+ Book a Lesson` CTA in the `Upcoming Lessons` header.
   - Move `< >` scroll arrows into the right side of section headers (`[ < ] [ > ]`) and auto-hide them in `initLessonCardsScroll()` when scrolling is unnecessary.
   - Add a conditional **Pending Requests** strip directly above `Upcoming Lessons` (rendered only when `pending_bookings` exists) with soft amber `Awaiting Confirmation` badge, date/time + timezone, hold note, click-to-open `#lessonDetailModal`, and modal/inline-confirmed `Cancel Request` (no `window.confirm()`).
   - Hide `Past Lessons` completely when empty (`not past_bookings`) and replace the empty `Upcoming Lessons` dashed box with a warm welcome card (`Book Your First Lesson →` + link to `/guide/`).
2. **Unified Lesson Cards (`_lesson_card_items.html`, `_past_lesson_card_items.html`, `static/js/main.js`, `static/css/style.css`):**
   - Remove visible `Regular Lesson` pill (preserve `data-lesson-type` attribute for JS/tests and ensure `updateLessonJoinWindows()` does not re-inject a `Regular Lesson` badge).
   - Merge duration inline with time (`11:00 – 11:50 · 50 min`) and align card body content uniformly (`align-items: flex-start` + uniform card heights) so 1-badge and 2-badge cards never misalign vertically.
   - Style `Past Lessons` with calmer `--bg-subtle` surface, subtle `Lesson Note` indicator when `completion_note` exists, and outline `★ Leave Review` button so `Join Lesson` + `● Live Now` remains the sole solid orange CTA.
3. **Teacher Dashboard Cleanup (`templates/booking/teacher_dashboard.html`, `static/css/style.css`):**
   - Move `Availability` (`data-bs-target="#scheduleModal"`) into the top header action bar alongside `Lesson Requests` and `Pending Reviews`, fix mobile 2-line button wrapping and `.badge-count` clipping, preserve horizontal scrollable `Upcoming Lessons` and `Past Lessons` rows, and **remove the redundant bottom `.teacher-tools-section`** (since `Scheduling & Availability` was its sole card).
4. **Shared `#lessonDetailModal` & Interactive Star Review (`templates/partials/_lesson_detail_modal.html`, `booking/views.py`, `static/js/main.js`):**
   - Replace text `Message` header button with a circular `36×36` icon button (`title="Message teacher"` / `"Message student"`).
   - Split `.lesson-detail-notice` into semantic variants (`notice-neutral`, `notice-warning`, `notice-success`).
   - Append viewer timezone (`({{ viewer_timezone }})`) to `date_time_label` and format package price without nested parentheses (`{{ booking.student_package.title }} · {{ booking.duration_display }} · ${{ booking.held_amount|floatformat:2 }} value`).
   - Move `Cancel Lesson` / `Request Cancellation` / `Open Dispute` into `.modal-footer`.
   - Update `Dispute Resolved` student copy to warm 2nd-person, distinguishing package credit restoration vs. wallet USD refund.
   - Replace `1 2 3 4 5` numeric rating boxes with 5 accessible interactive stars (`★`) + live feedback label (`1/5 · Poor` … `5/5 · Excellent!`) and remove heavy shadow on `Submit Review`.
   - Replace `window.alert()` / `window.confirm()` in `initLessonDetailModalManager` and `initLessonRequestsManager` with inline confirmation panels and `#notificationToastContainer` toasts.

## Exact Files
- `booking/views.py`
- `booking/tests/` (dashboard pending strip, modal copy/TZ, review/cancel UX tests)
- `templates/booking/student_dashboard.html`
- `templates/booking/teacher_dashboard.html`
- `templates/partials/_pending_requests_strip.html` (new)
- `templates/partials/_lesson_cards.html`
- `templates/partials/_lesson_card_items.html`
- `templates/partials/_past_lesson_cards.html`
- `templates/partials/_past_lesson_card_items.html`
- `templates/partials/_lesson_detail_modal.html`
- `static/css/style.css`
- `static/js/main.js`
- `static/js/main.test.js`

## Acceptance Criteria
- [ ] Mobile Student Dashboard displays full-width unclipped Upcoming Lesson cards and Pending Requests (when present).
- [ ] Section header `[ < ] [ > ]` arrows never overlap card dates/avatars and hide automatically when content fits without scrolling.
- [ ] Students with `PENDING` bookings see them clearly above Upcoming Lessons and can cancel without browser `confirm()`.
- [ ] Empty new-student dashboard hides Past Lessons and shows the warm welcome card.
- [ ] Teacher Dashboard has `Availability` in the top action bar with unclipped mobile badges and no bottom `.teacher-tools-section`.
- [ ] `#lessonDetailModal` shows timezone, non-nested package value, circular chat icon, footer cancel actions, funding-aware `Dispute Resolved` copy, and interactive 5-star review UI.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput`
- JS: `node --test static/js/*.test.js`
