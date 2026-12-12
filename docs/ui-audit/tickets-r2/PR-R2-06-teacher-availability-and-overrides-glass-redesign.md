# PR-R2-06: Teacher Availability & Weekly Overrides Glass Redesign

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#6-teacher-availability--weekly-overrides-glass-redesign-pr-r2-06)  
**Blocked by:** `PR-R2-01`

## What to Build
1. **Verified Backend Slot-Generation Prerequisite (`WeeklyOverride.is_available=False`):**
   - Confirmed via `booking/services.py` (`get_availability_windows`, `get_available_start_times`) and `booking/tests/test_services.py` that `WeeklyOverride(is_available=False)` **already blocks whole-day slot generation and server-side `book_slot` validation** with zero changes to slot math or booking state-machine invariants.
   - Update `booking/views.py` (`teacher_weekly_override`, `teacher_weekly_override_add`) to stop filtering/hardcoding `is_available=True`:
     - Return both custom-hour overrides (`is_available=True`) and full-day off overrides (`is_available=False`) plus a chronological `upcoming_overrides` list.
     - Accept `is_available` (`true`/`false`), single `date` or `start_date`/`end_date` range (expanding safely inside `transaction.atomic()`), and clean replacement when switching an existing date to `Unavailable all day` without breaking `WeeklyOverride.clean()` rules.
2. **Regular Schedule — Cal.com-Style Horizontal Glass Rows (`templates/booking/teacher_dashboard.html`, `static/js/main.js`, `static/css/style.css`):**
   - Replace the 24h 7-column timetable matrix (`#4ed2b7` teal grid + drill-down panel) with 7 horizontal Glassmorphism weekday rows (`Mon`–`Sun`):
     - Semantic `Available / Day Off` toggle switch per day.
     - Inline time-range chips / `<select>` start–end editors + `+ Add hours` & `×` remove buttons right inside each row (no back-and-forth drill-down).
     - `Copy to...` multi-day popover (`Weekdays Mon–Fri` or specific days) to copy a day's hours in one click.
     - Accessible labels on all buttons/inputs and clean vertical stacking on `390×844` mobile.
3. **Weekly Overrides Redesign (`templates/booking/teacher_dashboard.html`, `static/js/main.js`, `static/css/style.css`):**
   - Replace the cramped 24h override grid (where mobile `9 Wed` headers spill into `00:00`) with an unambiguous **Add Override** panel (date or date-range picker + radio options: `Unavailable all day` vs. `Custom hours` with start–end intervals) + chronological **Upcoming Overrides** list with one-click delete.
   - Replace all `window.alert()` / `window.confirm()` calls inside `#scheduleModal` with inline validation errors and `#notificationToastContainer` feedback.

## Exact Files
- `booking/views.py`
- `booking/tests/test_weekly_override_views.py`
- `templates/booking/teacher_dashboard.html`
- `static/css/style.css`
- `static/js/main.js`
- `static/js/main.test.js`

## Acceptance Criteria
- [ ] `Regular Schedule` renders 7 Glassmorphism horizontal weekday rows with inline time pickers, `Day Off` toggle, and `Copy to...` action on both Desktop and Mobile (`390×844`).
- [ ] `Weekly Overrides` lets the teacher pick a single date or date range and clearly choose `Unavailable all day` (`is_available=False`) or `Custom hours` (`is_available=True`).
- [ ] Setting `Unavailable all day` creates `WeeklyOverride(is_available=False)` and blocks all student booking slots on `/dashboard/student/booking/` for that day (and removes Teacher Calendar availability highlight).
- [ ] Upcoming overrides render in a clean chronological list with one-click delete and zero `alert()`/`confirm()` dialogs.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput` (extend `test_weekly_override_views.py` for `is_available=False` and date-range override creation + slot blocking integration check).
- JS: `node --test static/js/*.test.js`
