# PR-R2-04: Student Calendar Redesign & Teacher Calendar Polish

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#4-student-calendar-redesign--teacher-calendar-polish-pr-r2-04)  
**Blocked by:** `PR-R2-01`, `PR-R2-03`

## What to Build
1. **Student Calendar Single Toolbar & Cell Cleanup (`templates/booking/student_calendar.html`, `templates/partials/_calendar_grid.html`, `booking/services.py`, `booking/views.py`):**
   - Consolidate the 3-row header (`Calendar`, floating `Display`, `< December 2026 >`) into a single aligned toolbar row (`Calendar` + TZ pill left, `< Month Year >` + `Today` center, `Display ▾` right), removing the `position: absolute` / `padding-right: 175px` workaround.
   - Surface active `Live Now` bookings (`is_live`) directly in calendar cells (`data-is-live="true"` + pulsing dot + `Live` tag).
   - Remove repetitive teacher name from single-teacher cells (controlled by `show_teacher_name` context flag defaulting to `False` for single-tenant, extensible for future multi-teacher) and display `11:00 · 50m` cleanly.
2. **Mobile Calendar Agenda Pattern (`< 768px`) (`templates/partials/_calendar_grid.html`, `static/css/style.css`, `static/js/main.js`):**
   - Eliminate the `min-width: 560px` horizontal clipping of `Thu`–`Sat` on mobile.
   - Render a compact 2-row header + full-width 7-column month grid showing day numbers and colored status dots (`●`) + a **Selected-Day Agenda** card list below (auto-selecting `today` or the first day with lessons in the month; tapping any agenda card opens `#lessonDetailModal`).
3. **Filter Colors, Labels & Teacher Calendar Polish (`student_calendar.html`, `teacher_calendar.html`, `static/css/style.css`, `static/js/teacher_calendar.js`):**
   - Separate `Pending` (amber `#D97706`) from `Expired` (muted gray `#94A3B8`) across both calendars.
   - Rename `"Disputing"` UI filter label to **`In Dispute`** and style `.status-checkbox` / `.student-checkbox` with `accent-color: var(--brand-primary)`.
   - On Teacher Calendar (`teacher_calendar.html`, `static/css/style.css`): increase `.fc-availability-bg` contrast against white cells, fix overlapping event text truncation (`"11:00 - 11:5"`) by keeping concise non-clipped time formatting and ellipsis on student title, and shorten the student search placeholder to `"Search students..."`.

## Exact Files
- `booking/services.py`
- `booking/views.py`
- `booking/tests/`
- `templates/booking/student_calendar.html`
- `templates/booking/teacher_calendar.html`
- `templates/partials/_calendar_grid.html`
- `static/css/style.css`
- `static/js/main.js`
- `static/js/teacher_calendar.js`
- `static/js/teacher_calendar.test.js`

## Acceptance Criteria
- [ ] Desktop Student Calendar uses one unified toolbar row with a `Today` button and zero absolute positioning hacks.
- [ ] Live lessons are visibly highlighted in Student Calendar and open `#lessonDetailModal` on click.
- [ ] On mobile (`390×844`), all 7 columns (`Sun`–`Sat`) fit cleanly inside viewport width with status dots and a working Selected-Day Agenda list underneath.
- [ ] `Pending` and `Expired` use clearly distinct colors, `"Disputing"` reads `"In Dispute"`, and checkboxes use brand `accent-color`.
- [ ] Teacher Calendar overlapping events do not clip time strings (`"11:00 - 11:5"`), availability tint is clearly perceptible, and `"Search students..."` does not truncate.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput`
- JS: `node --test static/js/*.test.js`
