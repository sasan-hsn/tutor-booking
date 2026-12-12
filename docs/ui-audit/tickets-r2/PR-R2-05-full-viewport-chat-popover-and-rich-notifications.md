# PR-R2-05: Full-Viewport Chat, Inline System Dividers, Quick Message Popover & Rich Notifications

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#5-full-viewport-chat-quick-message-popover--rich-notifications-pr-r2-05)  
**Blocked by:** `PR-R2-01`, `PR-R2-03`

## What to Build
1. **Full-Viewport Chat Framing & Landmarks (`templates/dashboard_base.html`, `templates/chat/inbox.html`, `templates/chat/conversation_detail.html`, `static/css/style.css`):**
   - Apply `.dashboard-content--flush` on chat pages so `.chat-split-layout` / `.chat-container` fill `calc(100vh - var(--topbar-height))` edge-to-edge without outer cream margins, nested card shadows, or dual page scrollbars.
   - Fix `<title>` trailing dash (`{{ site_name }}` undefined), replace inner `<main class="chat-split-main">` with `<section>` (eliminating nested `<main>` landmarks), and remove double focus outline on `#chatInput`.
2. **Chat Header, `Next Lesson` Bar & Inline System Dividers (`templates/chat/conversation_detail.html`, `templates/chat/includes/_conversation_list.html`, `static/css/style.css`):**
   - Fix missing counterpart avatar by replacing `counterpart.profile_picture` with `{% user_avatar counterpart 40 %}`.
   - Slim `Next Lesson` banner to a single clean line (wrapping cleanly on mobile without orphaned `"AM"`), standardize `Join Lesson` to `.btn-accent`, drop `View in Dashboard`, and wire clicking `Next Lesson` to open `#lessonDetailModal`.
   - Replace bulky `.chat-system-event-pill` cards with subtle centered horizontal dividers (`——— ✓ Lesson confirmed · Thu, Dec 10, 11:00 AM ———`), suppress stale `"Review Request →"` links on resolved/past booking events, format WS system-event timestamps in `user.timezone`, and use compact relative timestamps (`5d ago`, `Dec 6`) in the Teacher Inbox sidebar.
3. **Topbar Quick Message Popover (`templates/dashboard_base.html`, `chat/views.py`, `chat/urls.py`, `static/js/notifications.js`):**
   - Upgrade `#chatInboxBtn` into a Bootstrap dropdown matching `#notificationDropdownBtn`, lazy-loading `GET /messages/recent-popover/` on open to show:
     - **Student:** last 3–4 messages + `Open full chat →` (no inline reply input to avoid mis-sends or lost drafts).
     - **Teacher:** top 4–5 recent student threads with avatar, unread badge, compact timestamp (`5d ago`), and snippet + `Open Messages →`.
4. **Rich Booking Notifications & Dropdown Polish (`booking/notifications.py`, `templates/dashboard_base.html`, `static/js/notifications.js`, `static/css/style.css`):**
   - Format `booking.start_at` in `ZoneInfo(recipient.timezone)` inside booking notification messages (`notify_booking_requested`, `notify_booking_confirmed`, `notify_booking_declined`, `notify_cancellation_requested`, `notify_booking_cancelled`, `notify_booking_expired`, `notify_lesson_reminder_24h_student`).
   - Use compact relative timestamps (`3d ago`), fix internal horizontal scrollbar in `#notificationDropdownMenu`, and hide `#markAllReadBtn` (`d-none`) when unread count is `0`.

## Exact Files
- `booking/notifications.py`
- `booking/tests/test_notifications.py`
- `booking/tests/test_realtime_notifications.py`
- `chat/views.py`
- `chat/urls.py`
- `chat/tests/`
- `templates/dashboard_base.html`
- `templates/chat/inbox.html`
- `templates/chat/conversation_detail.html`
- `templates/chat/includes/_conversation_list.html`
- `static/css/style.css`
- `static/js/notifications.js`
- `static/js/notifications.test.js`

## Acceptance Criteria
- [ ] `/messages/` spans full viewport height with no nested margins, dual scrollbars, nested `<main>`, or trailing `" – "` title.
- [ ] Chat header renders the actual counterpart profile photo for both Student and Teacher.
- [ ] `Next Lesson` bar is slim, uses orange `.btn-accent` for `Join Lesson`, opens `#lessonDetailModal` on click, and wraps cleanly on mobile.
- [ ] Chat system events render as inline dividers with user-timezone timestamps, and Teacher Inbox displays compact timestamps (`5d ago`).
- [ ] Topbar Messages icon opens a Quick Message Popover previewing recent messages/threads without an inline reply form.
- [ ] Booking notifications include exact lesson date/time in recipient's local timezone, `#notificationDropdownMenu` has zero horizontal scroll, and `Mark all as read` is hidden at `0 unread`.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput` (update exact notification message assertions in `test_notifications.py` and `test_realtime_notifications.py`).
- JS: `node --test static/js/*.test.js`
