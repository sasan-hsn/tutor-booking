# Tutor Booking

Online booking and management platform for independent 1-on-1 language tutoring.

## Language

**Booking**:
A scheduled lesson session between a student and a teacher with a defined start and end time.
_Avoid_: Appointment, session, reservation

**Lesson Request (Pending Booking)**:
A booking created by a student that awaits teacher review to be accepted or declined.
_Avoid_: Pending reservation, appointment inquiry

**Cancellation Request**:
A formal request initiated by a student to cancel a confirmed booking, awaiting teacher review and resolution (approve or decline/keep).
_Avoid_: Cancellation inquiry, drop request, refund ticket

**Confirmed Booking**:
A booking accepted by the teacher that is scheduled to take place.
_Avoid_: Approved lesson, booked appointment

**Expired Booking**:
A pending booking whose scheduled start time has passed without the teacher accepting or declining it.
_Avoid_: Missed booking, abandoned request

**Cancelled Booking**:
A booking that was explicitly declined by the teacher, cancelled via mutual agreement, or marked as not held after completion time.
_Avoid_: Voided booking, deleted lesson

**Completed Booking**:
A confirmed booking that has taken place and was marked as completed by the teacher, unlocking the ability for the student to leave a review.
_Avoid_: Finished lesson, done booking

**Awaiting Resolution**:
The state of a confirmed booking after its scheduled end time has passed, during which the teacher must mark it as completed or not held.
_Avoid_: Unresolved lesson, pending completion

**Lesson Note**:
A written summary, homework assignment, or feedback provided by the teacher for a completed booking, visible to both the teacher and the student on the lesson detail view.
_Avoid_: Completion note, teacher remark, class memo, lesson comment

**Lesson Option**:
A selectable lesson configuration presented on the booking page (`trial`, `regular_25`, `regular_50`) defining a lesson type, duration, and funding source (an active Lesson Package or Available Balance).
_Avoid_: Booking tier, product plan, package variant, booking package

**Trial Lesson**:
An introductory, discounted or free 25-minute lesson offered to first-time students who have no prior bookings (`pending`, `confirmed`, `completed`, or `disputing`) with the teacher.
_Avoid_: Demo lesson, sample class

**Regular Lesson**:
A standard-priced lesson booked at either a 25-minute or 50-minute duration at the teacher's established rates.
_Avoid_: Standard lesson, paid lesson

**Lesson Reminder**:
An automated communication sent to a student and teacher prior to a confirmed booking's scheduled start time, delivered across email and in-platform notification channels.
_Avoid_: Lesson alert, booking notification, calendar ping

**In-Platform Lesson Reminder**:
A time-triggered in-platform notification delivered via WebSocket and persistent dropdown bell prior to a confirmed booking's start time (24 hours prior for students, 1 hour prior for both students and teachers) with direct navigation to the targeted dashboard lesson card.
_Avoid_: In-app class alert, popup reminder, bell ping

**In-Platform Notification**:
A persistent, real-time alert delivered to a user's notification bell and dropdown, triggered by booking lifecycle transitions (e.g. `booking_requested`, `cancellation_requested`, `booking_confirmed`).
_Avoid_: Bell alert, popup notice, system message

**Request Resolution**:
The definitive action taken by a teacher to resolve a student request (accepting or declining a pending lesson request, or approving or declining a cancellation request). Resolving a request consumes the student's submission and automatically marks all corresponding actionable in-platform notifications as read.
_Avoid_: Dismissal, request closing, manual read marking

**Meeting Link**:
A video conference URL (e.g., Google Meet, Zoom) associated with a teacher where the online lesson takes place.
_Avoid_: Classroom URL, video room, lesson link

**Lesson Join Window**:
The active time window starting prior to a confirmed booking's scheduled start time and extending past its scheduled conclusion, during which the meeting link is accessible to the student and teacher.
_Avoid_: Class window, meeting window, call access period, live room session

**Verified User**:
An account whose email address has been confirmed through an email verification link.
_Avoid_: Activated account, confirmed user

**Unverified User**:
An account whose registered email address has not yet been confirmed via verification link.
_Avoid_: Inactive account, unconfirmed user

**Pending Email Change**:
An in-progress transition where a user requests to change their registered email address; the current address remains active and verified until the new address is confirmed via verification link.
_Avoid_: Unconfirmed email swap, email update request

**Verification Token**:
A time-limited, cryptographically signed token used to prove ownership of an email address.
_Avoid_: Activation code, confirmation hash, verification key

**Revocation Link**:
A one-click security URL included in advisory emails that allows an account holder to immediately terminate an unauthorized pending email change.
_Avoid_: Undo link, cancellation button

**Linked Identity**:
An external sign-in identity (such as a Google account identified by its immutable provider subject identifier) attached to a student account as a sign-in credential, distinct from the account's primary platform email address.
_Avoid_: Social profile, connected email, third-party account, SSO link

**Google-Only Account**:
A student account that signs in solely through a linked Google identity and has no platform password set.
_Avoid_: Passwordless user, OAuth-only user, social-only account, external user

**Login Lockout**:
A temporary security block on authentication attempts for a specific (IP address, account) or client after repeated failed login attempts.
_Avoid_: Account ban, account suspension, IP blacklist

**Rate-Limited Client**:
A client IP or user currently restricted from performing sensitive actions (such as logging in or requesting verification emails) due to exceeding request frequency thresholds.
_Avoid_: Blocked client, throttled user, banned visitor

**Global IP Ceiling**:
A sliding-window rate limit restricting total failed authentication attempts originating from a single IP address across all usernames to mitigate horizontal password spraying and distributed credential stuffing.
_Avoid_: IP blacklist, IP ban, server firewall block

**Database Snapshot**:
A point-in-time, gzip-compressed SQL export (`.sql.gz`) of the entire PostgreSQL database generated by `pg_dump`.
_Avoid_: Database image, DB export, SQL dump file

**Media Archive**:
A compressed tarball (`.tar.gz`) archiving all user-uploaded profile pictures and assets in the `./media` directory corresponding to a backup point.
_Avoid_: Asset backup, image dump, uploads zip

**Disaster Recovery Drill**:
A scheduled, non-destructive test execution of the restore pipeline into an isolated target environment to verify data integrity and application functionality without risking live production data.
_Avoid_: Dry run, restore simulation, mock recovery

**Integrity Verification**:
An automated sanity check validating that a restored database possesses valid schema migrations, relational integrity across users and bookings, and readable password hashes.
_Avoid_: Health check, smoke test

**Upcoming Lessons**:
The dashboard collection of confirmed bookings scheduled in the future (`end_at >= now`), including bookings awaiting resolution for teachers.
_Avoid_: Future bookings, active bookings, scheduled appointments

**Past Lessons**:
The dashboard collection of lessons that have already taken place, comprising completed bookings and, for students, bookings awaiting teacher resolution.
_Avoid_: Lesson history, completed classes, archived lessons

**Notification Channel**:
An authenticated real-time WebSocket connection scoped to a specific user through which newly emitted in-platform notifications are pushed to active browser sessions.
_Avoid_: Event stream, socket pipe, notification socket

**Unread Notification Count**:
The tally of active notifications for a user that have not yet been marked as read or dismissed, surfaced as a badge count on the topbar bell icon.
_Avoid_: Pending badge, alert tally, unread counter

**Lesson Request Badge Count**:
The visible tally of actionable pending items awaiting teacher attention on the teacher dashboard, comprising pending lesson requests and student cancellation requests.
_Avoid_: Request counter, pending badge, alert tally

**Notification Dropdown**:
The dashboard topbar interface listing the user's recent notifications, unread state, direct action links, and bulk read actions.
_Avoid_: Notification center, alert box, notification drawer

**Conversation**:
A persistent, 1-on-1 communication channel between a specific student and teacher.
_Avoid_: Chat room, message thread, DM box, dialogue

**Message**:
A discrete communication entry within a conversation, containing text or system-generated event metadata.
_Avoid_: Chat post, communication, text entry

**Booking Anchor**:
An inline context reference or card embedded in a conversation timeline linking messages to a specific booking.
_Avoid_: Lesson tag, booking reference, appointment badge

**Unread Message Count**:
The tally of messages within a conversation or across all conversations that have not yet been viewed by the recipient.
_Avoid_: Pending message count, chat badge counter

**Message Email Digest**:
A debounced, batched email sent to an offline recipient when new messages remain unread after a defined cooldown period.
_Avoid_: Chat notification email, message alert mail

**Conversation Watermark**:
A strictly monotonic message pointer recorded per participant on a conversation representing the highest message ID viewed by that user.
_Avoid_: Read position, scroll mark, message checkpoint

**Active Chat Presence**:
The real-time state indicating whether a participant currently maintains an active WebSocket connection to a specific conversation room.
_Avoid_: User online status, socket connection state

**Message Cursor**:
A sequential message identifier used for reverse chronological pagination when loading older conversation history.
_Avoid_: History offset, scroll offset

**System Message**:
A message automatically generated by platform services to record significant booking or lifecycle events as structured timeline cards in a conversation.
_Avoid_: Audit alert, bot message, system post

**Typing Indicator**:
An ephemeral real-time signal transmitted via the channel layer to notify room participants that a user is actively composing text.
_Avoid_: Typing ping, writing status, keystroke alert

**Conversation Inbox**:
The dashboard interface listing a user's active conversations sorted by most recent activity, displaying counterpart identity, latest message preview, and unread counters.
_Avoid_: Chat list, message box, thread directory


