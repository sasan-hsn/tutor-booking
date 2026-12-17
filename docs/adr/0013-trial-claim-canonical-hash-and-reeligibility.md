# 13. Canonical-Email TrialClaim Anti-Abuse and Settlement-Reason Re-Eligibility

Date: 2026-12-16

## Status

Accepted

## Context

`is_trial_eligible()` previously granted a `$0` Trial Lesson whenever a student had zero bookings in `[PENDING, CONFIRMED, COMPLETED, DISPUTING]`, unintentionally allowing unlimited repeat trials after `CANCELLED` bookings (including `STUDENT_ABSENT` and `LATE_CANCEL`, which transition `Booking.status` to `CANCELLED`), after `EXPIRED` bookings, or across email `+tag` / Gmail dot aliases. Furthermore, `deactivate_and_anonymize_user()` scrubs `User.email` to `deleted_<id>@anonymized.local` for GDPR/PII compliance, which would allow a user to consume a free trial, deactivate their account, and re-register for another free trial if eligibility relied solely on live `User` rows.

## Decision

1. **Settlement-Reason-Aware Trial Re-Eligibility (`booking.services.is_trial_eligible`)**:
   - **Restores eligibility:** `TEACHER_DECLINED`, `TEACHER_CANCELLED`, `NOT_HELD_TEACHER_FAULT`, and `EXPIRED_PENDING` (when the teacher did not respond before start time).
   - **Consumes eligibility permanently:** `COMPLETED`, `DISPUTING`, `PENDING`, `CONFIRMED`, `STUDENT_ABSENT`, and `LATE_CANCEL` (`<24h`).
   - **Timely Student Reschedule Allowance:** A timely `STUDENT_CANCELLED` (`>24h` prior to start) preserves trial eligibility **once** (1 allowed reschedule); a second timely cancellation consumes trial eligibility permanently.
2. **Salted Canonical-Email Hash (`TrialClaim`)**:
   - Canonicalize emails (lowercasing, stripping `+tag` suffixes on supported providers, and removing dots on Gmail/Googlemail local-parts) and compute a keyed HMAC/SHA-256 `canonical_email_hash` using a dedicated configurable Django setting/environment variable (`TRIAL_CLAIM_HMAC_KEY`, falling back deterministically from a stable fallback/secret configuration when unset) so hashes remain consistent across deployments.
   - Persist a Tenant-scoped `TrialClaim` record when a student books/consumes a trial (keeping active status until forfeited or completed).
   - Duplicate canonical emails are **not** blocked from registering a regular account, **but** subsequent or re-registered accounts sharing an existing consumed `TrialClaim` hash are denied `$0` Trial Lesson eligibility.
   - `deactivate_and_anonymize_user()` continues scrubbing PII on `User` while leaving the non-reversible `TrialClaim` hash intact.
3. **Disposable Domain & IP Throttling**:
   - Block known disposable email domains at signup and rate-limit signup / trial request bursts per client IP.

## Consequences

- `Booking.Status.CANCELLED` no longer uniformly grants trial eligibility; any reader inspecting `is_trial_eligible()` must consider `settlement_reason` and the 1-reschedule cap.
- Account deactivation remains PII-clean while closing the delete-and-re-register free trial loophole.
- Requires keeping `TRIAL_CLAIM_HMAC_KEY` stable in production `.env` across deploys (rotating the key invalidates prior deduplication matches).

## Implementation Notes (#412)

- **Backfill via Management Command (`backfill_trial_claims`)**: Historical trial backfilling lives in the idempotent `backfill_trial_claims` management command (`--dry-run` supported) rather than a `RunPython` step inside migration `0017`, allowing operators to configure `TRIAL_CLAIM_HMAC_KEY` in production `.env` before hashing legacy records.
- **Per-Booking Settlement Idempotency (`Booking.trial_claim_settled`)**: Migration `0018` adds `Booking.trial_claim_settled`, enforced atomically in `settle_trial_claim_for_booking()` prior to locking `TrialClaim` so replayed settlements or repeated backfill runs never double-increment `timely_cancel_count` or overwrite newer `ACTIVE_HOLD` states.
- **Short-Notice & Stale `PENDING` Trials**: Direct cancellation of a `PENDING` trial inside the `<24h` window (`now > start_at - 24h`) settles with `action="release"` and `reason=LATE_CANCEL` (`TrialClaim` → `CONSUMED` without consuming the `>24h` timely reschedule allowance), while `PENDING` requests past `start_at` expire as `EXPIRED_PENDING` (`RELEASED`).
- **Dispute Settlement Mappings**: Paid trial dispute outcomes also synchronize `TrialClaim` state (`DISPUTE_STUDENT_FAVOR` and `DISPUTE_EXPIRED` release eligibility; `DISPUTE_TEACHER_FAVOR` consumes eligibility) so disputed trials never remain stuck in `ACTIVE_HOLD`.
