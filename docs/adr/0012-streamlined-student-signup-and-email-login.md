# 12. Streamlined Student Sign Up, Email-or-Username Login, and Auto-Generated Usernames

Date: 2026-12-16

## Status

Accepted (Decision #3 superseded by [ADR 0015](0015-student-google-oauth-oidc-pkce.md) on 2026-12-19)

## Context

`StudentSignUpForm` previously required international learners to invent a no-spaces `username`, type a password twice (`password1` + `password2`), and navigate an alphabetical IANA timezone dropdown starting at `Africa/Abidjan`. Meanwhile, `StyledAuthenticationForm` inherited Django's `AuthenticationForm` (requiring `username` rather than `email`), and internal platform routes (`/messages/with/<username>/`), teacher display name resolution (`TeacherProfile.display_name`), and legacy user displays rely on `User.username`. Reopening Google OAuth (`BACKLOG.md`) was evaluated and kept deferred for now to avoid third-party OAuth review, email-collision, and account-linking complexity at this stage.

## Decision

1. **Streamlined Student Registration (`accounts.forms.StudentSignUpForm`)**:
   - Remove the user-facing `username` and `password2` (confirm password) inputs from Student Sign Up; collect **First Name** (required) + **Last Name** (optional), **Email**, **Password** (single field with existing show/hide eye toggle), and **Timezone** (surfaced as an auto-detected editable pill with IANA alias normalization such as `Asia/Saigon` → `Asia/Ho_Chi_Minh`, rather than an alphabetical dropdown).
   - Auto-generate a unique, URL-safe `User.username` behind the scenes derived from the student's name/email local-part (with collision-safe suffixing), preserving compatibility with Django `AbstractUser` and existing `/messages/with/<username>/` routes.
2. **Email-or-Username Authentication (`accounts.forms.StyledAuthenticationForm`)**:
   - Update login lookup and rate-limiting normalization so users can authenticate with either their **Email** (case-insensitive via `unique_lower_email`) or their **Username** (preserving existing student/teacher username logins).
3. **Google OAuth Remains Deferred**:
   - Social Sign-In stays deferred per `BACKLOG.md`; the streamlined password signup + public `Availability Preview` path captures immediate CRO gains without external provider lock-in.
   - _Superseded on 2026-12-19 by [ADR 0015](0015-student-google-oauth-oidc-pkce.md), which implements student-only Google OAuth 2.0 / OIDC with PKCE._

## Consequences

- Existing users (including teachers) continue logging in with either username or email without migrating existing accounts.
- Removing `username` from Student Sign Up would be non-trivial to reverse cleanly once cohorts exist without usernames they chose themselves; `Email` becomes the primary student identifier across login and verification UX.
- `User.get_full_name()` is populated reliably at registration, avoiding raw auto-generated slugs in lesson cards, chats, and reviews.
