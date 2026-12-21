# Backlog — Post-CS50 "Industrial Phase"

Status: fresh recovery/deployment bugs are already fixed (media/static 403 issue — see CLAUDE.md "Deployment architecture" section). Everything below is still open.

## 🐞 Bugs
- [x] No password reset/recovery flow — a user who forgets their password has no way to recover their account (#152)
- [x] Lesson request stays `pending` indefinitely, even after its scheduled time has passed (should auto-expire) (#154)
- [x] Student can submit duplicate trial requests while one is already pending (#150)

## 🎨 Unfinished features / UI polish
- [x] "Join Lesson" direct meeting access on lesson cards for teacher and student (activates during the Lesson Join Window, 10 minutes before start through 10 minutes after end of lesson, linking directly to the teacher's meeting link) (#221)
- [x] Pagination for the Upcoming/Past sections in both dashboards (#207, #208, #209)
- [ ] Teacher-configurable Instant Tutoring buffer (currently hardcoded to 1 hour — see CLAUDE.md)
- [x] Allow teachers to add or edit lesson notes on completed bookings (#250)
  - Allow teachers to add notes retroactively if skipped during resolution, or edit existing notes on completed lessons.
- [ ] Visual/styling pass on `profile_settings.html`
- [ ] Visual/styling pass on the Past Lessons section
- [ ] WeeklyOverride "mark whole day off" toggle (currently requires filling Start/End inputs)
- [x] Teacher dashboard Past Lessons section (#207, #209)
- [ ] Visual polish pass on the landing page (pricing card section + hero section flagged specifically)
- [x] feat(dashboard): real-time lesson request badge counter sync for teacher dashboard (#239, #241, #242, #244, #245)
  - When a student submits, cancels, or reschedules a lesson request, real-time WebSocket events update the notification bell and sync the teacher's "Lesson Requests" tab/button badge count without a manual page refresh.

## 🔒 Security & infrastructure (recommended priority: before new user-facing features)
- [x] Email verification & address lifecycle (#181, #182, #183, #184, #185, #186)
  - [x] Email verification at signup (asynchronous token via Celery, soft-gate booking submission & teacher publishing gate) (#182, #184)
  - [x] Allow email change in profile settings (verify new email via confirmation link before swapping, safe revocation link) (#185)
  - [x] Auto-verify email upon successful password reset (#186)
- [x] Rate limiting on the login view (brute-force protection) (#192, #193, #194, #195)
  - [x] Non-field error alert banner on login page (#193)
  - [x] Compound (IP, username) login rate limiting & pre-auth short-circuit (#194)
  - [x] Global IP ceiling on login & structured security audit logging (#195)
- [x] Error monitoring in production (e.g. Sentry — free tier is enough at this scale) (#199)
- [x] Actually test restoring from a `.sql.gz` backup file (an untested backup is a risk) (#201, #202, #203, #204, #205)
- [x] Rate limiting and access control (e.g. invite gating) on the Teacher Sign Up endpoint (`/accounts/signup/teacher/`, `accounts.views.teacher_signup`) — default-closed with `TEACHER_SIGNUP_ENABLED`, optional `TEACHER_SIGNUP_INVITE_CODE` (`hmac.compare_digest`), staff bypass, and dedicated per-IP rate limiting (#439)

## 🚀 Major planned features (rough priority order)
- [x] Celery + Redis background task infrastructure & automated email notifications (Booking confirmations, reminders, cancellations, auto-expire sweep, teacher daily digest, Brevo HTTP API integration, resilient broker dispatch) (#160, #178, #180)
- [x] In-platform notifications & dashboard alerts — real-time WebSocket alerts & topbar dropdown via Django Channels, ASGI, and Redis (see ADR 0007) (#226)
- [x] feat(booking): scheduled in-platform lesson reminders via Celery Beat (#265)
  - Extend the notification system to emit in-platform real-time reminders alongside existing reminder emails:
    - 24 hours before lesson start: Send reminder notification to student with action_url linking to dashboard/lesson detail.
    - 1 hour before lesson start: Send urgent reminder notification with direct meeting link.
  - Integration point: Hook into existing Celery periodic reminder tasks using `create_and_send_notification`.
  - Ensure idempotency so duplicate notifications are never emitted for the same lesson.
- [x] Student↔teacher messaging — real-time chat via Django Channels/WebSockets built on top of the ASGI foundation established in ADR 0007 (see ADR 0008) (#252, #253, #254, #255, #256, #257, #258)
- [x] feat(chat): role-aware messaging navigation, tenant entry points, and split-view inbox (see ADR 0009) (#271, #272, #273, #274, #275, #276)
  - [x] Bidirectional initiation route (`/messages/with/<username>/`) with role and tenant boundary validation (#272)
  - [x] Booking-anchored message shortcuts on upcoming/past lesson cards and lesson details modal (#273)
  - [x] Prospective student inquiry messages flow and timeline empty state (#274)
  - [x] Role-aware inbox: direct single-pane view for students; responsive 2-pane split-view for teachers (#275)
  - [x] Real-time notification metadata broadcast for live teacher split-view list synchronization (#276)
- [ ] Legal pages (Terms of Service / Privacy Policy) — required before payments go live
- [ ] Payments & prepaid financial core (PR 1 through PR 5) (see [docs/specs/prepaid-financial-core-and-wallet.md](docs/specs/prepaid-financial-core-and-wallet.md), master design in [docs/payments-design.md](docs/payments-design.md), and rollout plan in [docs/payments-rollout-plan.md](docs/payments-rollout-plan.md))

## 🔮 Architecture & Integrations — future / low priority
- [ ] Direct Google Meet API integration — automatically generate and attach unique Google Meet room links per booking (replaces static teacher meeting link)
- [x] Social Auth (Google Sign-In / OAuth) — student-only OAuth 2.0 / OIDC with PKCE (`google-auth`), Linked Identity management, and Google-Only Account lifecycle (see ADR 0015) (#423, #424, #425, #426, #427, #428)
- [ ] JWT / separate API layer — only if/when a mobile app or public third-party API is built. Do NOT use this to replace the current session-based auth on the main site (see CLAUDE.md, Architecture Decisions #4, for the reasoning already worked through).

## Notes
- More items may be added as the developer continues reviewing the project.
- This list intentionally does not include CS50-submission items — those are all complete.
