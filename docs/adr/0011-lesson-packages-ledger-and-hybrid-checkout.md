# 11. Lesson Packages Ledger Isolation, Single-Lesson Boundary, and Hybrid Checkout

Date: 2026-12-05

## Status

Accepted

## Context

Evolving `tutor-booking` from a "top-up wallet first, then book single lessons" workflow (ADR-01) into a storefront selling discounted multi-lesson packages introduces four architectural tensions across `wallet`, `payments`, and `booking`:

1. **Wallet Bucket vs. Booking Holds**: `Wallet` enforces `settled_balance >= reserved_balance` backed by immutable `LedgerEntry` rows. Moving booked package credit value out of `package_balance` into `reserved_balance` at booking time and back on cancellation would require extra hold/release ledger entries and break the direct invariant `Wallet.package_balance == SUM(StudentPackage.remaining_value)`.
2. **Lock Ordering Across Packages, Bookings, Orders, and Payouts**: `mark_payment_successful` acquires `Order -> Payment -> Wallet`, `settle_booking` acquires `TeacherProfile -> Booking -> Wallet`, and `Payout` flows acquire `Wallet -> Payout`. Locking `StudentPackage` *before* `Wallet` during booking or cancellation while Auto-Fulfill creates/updates `StudentPackage` under an existing `Wallet` lock (`Order -> Payment -> Wallet`) would create an inverted lock cycle and risk PostgreSQL deadlocks.
3. **Single-Lesson Storefront Purchases vs. `StudentPackage(1)`**: Modeling a 1-lesson storefront click as `StudentPackage(total_credits=1)` would unnecessarily lock funds out of `Wallet.available_balance`, pin them to a single duration, clutter `My Packages`, and force a package-cancellation step to withdraw unused funds.
4. **Hybrid Shortfall Orders vs. `$20` Minimum Top-Up**: `Order` and `crypto_usdt` review rules previously rejected or flagged deposits below `tenant.min_topup_amount` (`$20.00`) and assumed a single generic pending top-up order per `(tenant, student)`.

## Decision

1. **Keep Package Credit Value in `Wallet.package_balance` Until Terminal Consumption**:
   - `Wallet` adds `package_balance` with `available_balance = settled_balance - reserved_balance - package_balance` and database constraint `settled_balance >= reserved_balance + package_balance`.
   - `LedgerEntry` adds `package_after` (migrated via PostgreSQL metadata-only `db_default=Decimal("0.00")` to avoid triggering `trg_immutable_ledger_entry`) and six package entry types (`PACKAGE_LOCK`, `PACKAGE_CONSUME`, `PACKAGE_CLAWBACK`, `PACKAGE_RELEASE`, `PACKAGE_WAIVER`, `PACKAGE_EXPIRE_FORFEIT`).
   - While a package-funded booking is `PENDING`, `CONFIRMED`, or `DISPUTING` (`payment_status=RESERVED`), funds remain in `Wallet.package_balance` and reservation counts/amounts are tracked on `StudentPackage` (`reserved_credits`, `reserved_amount`). Terminal consumption emits `PACKAGE_CONSUME` (`-settled, -package`); timely release only updates `StudentPackage` counters without emitting ledger entries, preserving `Wallet.package_balance == SUM(StudentPackage.remaining_value)` and keeping `Wallet.reserved_balance` strictly for non-package cash holds and payouts.
2. **Global Acyclic Lock Hierarchy (`Wallet -> StudentPackage`)**:
   - All multi-entity transactions acquire locks strictly in the partial order: `TeacherProfile -> Order -> Payment -> Booking -> Wallet -> StudentPackage -> Payout`.
   - `Wallet` serves as the per-student mutex before inspecting or mutating `StudentPackage` rows (including FEFO selection and cancellation). `create_booking_with_hold` re-validates package `ACTIVE` status and available credits after locking `Wallet -> StudentPackage`, and `cancel_package` never acquires `Booking` locks after `Wallet`.
3. **Scope `StudentPackage` to Multi-Lesson & Custom Offers Only**:
   - Storefront `1 Lesson` cards (including eligible paid `Trial` lessons) route to `Book a Lesson` when `available_balance >= price`, or open a `SINGLE_LESSON_TOPUP` `Order` whose completion credits `Wallet.available_balance` and redirects to booking rather than creating a 1-credit `StudentPackage`.
4. **Purpose-Scoped `Order` Validation & `min_topup_amount` Bypass**:
   - `Order.order_purpose` distinguishes `WALLET_TOPUP` (enforces `tenant.min_topup_amount`), `PACKAGE_CHECKOUT` (carries `target_offer` + `locked_checkout_snapshot`), and `SINGLE_LESSON_TOPUP` (carries `target_lesson_option`).
   - `PACKAGE_CHECKOUT` and `SINGLE_LESSON_TOPUP` bypass `min_topup_amount` (both on `Order` creation and in `crypto_usdt` review gating) while retaining `DUST_THRESHOLD` (`$1.00`), `FIRST_DEPOSIT`, and `CEILING_THRESHOLD` (`$150.00`). Initiating a new `Order` auto-cancels an unclaimed, unpaid `PENDING` order while returning `409 Conflict` if an existing order has an active claim or verification in flight.

## Consequences

- **Deadlock-Free Concurrency & Exact Reconciliation**: `Wallet -> StudentPackage` eliminates lock cycles across booking, settlement, payout, and Auto-Fulfill, while keeping cash holds (`reserved_balance`) and package commitments (`package_balance`) cleanly reconcilable against `LedgerEntry` and `StudentPackage`.
- **Clean Storefront & Hybrid Checkout UX**: Small shortfalls (`< $20.00`) and single lessons flow through the existing BEP-20 USDT verification pipeline (with an optional `$20.00` quick-deposit button for `< $10.00` shortfalls) without violating real-money-only accounting (`ADR-02`).
- **Trade-Off**: Single-lesson storefront buyers who fund via `SINGLE_LESSON_TOPUP` are not insulated from a teacher rate increase occurring between payment confirmation and slot selection (mitigated by immediate WebSocket redirect to booking upon confirmation).
