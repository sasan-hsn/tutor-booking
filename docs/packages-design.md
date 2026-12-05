# Tutor Booking: Lesson Packages & Hybrid Checkout Architecture Specification
**Document Status**: Final Architecture Design (Approved)  
**Target Platform**: `englishwithmary.ir` (Single-teacher storefront, multi-tenant ready)  
**Date**: December 5, 2026  
**Related Docs**: [payments-design.md](file:///f:/projects/tutor-booking/docs/payments-design.md) · [ADR-0011](file:///f:/projects/tutor-booking/docs/adr/0011-lesson-packages-ledger-and-hybrid-checkout.md) · [GLOSSARY.md](file:///f:/projects/tutor-booking/GLOSSARY.md) · [CONTEXT.md](file:///f:/projects/tutor-booking/CONTEXT.md)

---

## 1. Executive Summary & Architectural Principles

This specification defines the **Lesson Packages (V1)** subsystem for `tutor-booking`. It evolves the storefront from a "top-up prepaid wallet first, then book single lessons" funnel into a direct package and single-lesson storefront backed by smart hybrid wallet settlement, exact penny-level ledger accounting, and deadlock-free concurrency.

### 1.1 Non-Negotiable Constraints
1. **Real-Money Only (`ADR-02`)**: Zero phantom bonus buckets. Packages discount the real USD unit price paid upfront (`total_paid`), and every dollar in `Wallet.settled_balance` represents real settled USD.
2. **Append-Only Ledger Immutability (`ADR-05`)**: Every change to `Wallet.settled_balance`, `Wallet.reserved_balance`, or `Wallet.package_balance` is backed by an immutable `wallet.LedgerEntry` protected by PostgreSQL trigger `trg_immutable_ledger_entry`. All schema migrations on `wallet_ledgerentry` MUST use metadata-only defaults (`db_default`) and never issue row-rewriting `UPDATE` statements.
3. **Zero Calendar Lockout Before Settlement**: Buying a package via async BEP-20 USDT never holds calendar time slots while awaiting blockchain confirmations or teacher deposit review. Students buy first, then book immediately or later.
4. **Hardened Financial Referential Integrity**: Financial models (`PackageOffer`, `StudentPackage`, `StudentPackageExpiryLog`, `Order`, `Payment`, `Wallet`, `LedgerEntry`, `Booking.student_package`) use `on_delete=models.PROTECT`; offers with purchases are archived (`is_active=False`), never hard-deleted.
5. **Single-Teacher Storefront, Multi-Tenant Ready**: All catalog offers, purchased packages, orders, ledger entries, and constraints are scoped to `accounts.Tenant`.
6. **V2 Extensibility Hooks Only**: Keep `lesson_format` (`ONE_ON_ONE`) and nullable future extension seams clean without building Group Class scheduling, Courses, or Shared Family Credit Pools in V1.

---

## 2. Scope Matrix (V1 vs. V1.5 vs. V2)

| Capability | V1 Scope | Notes / Disposition |
| :--- | :--- | :--- |
| **Standard Multi-Lesson Offers** | **In Scope** | 4 seeded `STANDARD` `PackageOffer` rows per tenant (`5x 50m`, `10x 50m`, `10x 25m`, `20x 25m`) priced dynamically off `TeacherProfile.lesson_price` / `lesson_price_25` via `discount_percent`. |
| **Single-Lesson Storefront Cards** | **In Scope** | `1 Lesson` cards (`25m`, `50m`, and eligible paid `Trial`) route via **Single-Lesson Checkout** into `Wallet.available_balance` + `Book a Lesson` (`SINGLE_LESSON_TOPUP`), NOT `StudentPackage(total_credits=1)`. |
| **Custom & Private Offers** | **In Scope** | Teacher-created `CUSTOM` offers (`DISCOUNT_PERCENT` or `FIXED_PRICE`, `PUBLIC` or `PRIVATE` restricted via `eligible_students` M2M). |
| **Smart Hybrid Checkout & Auto-Fulfill** | **In Scope** | Instant 1-click buy if `available_balance >= price`; exact shortfall `Order` otherwise (`min_topup_amount` bypassed; optional `$20.00` quick-fill for `< $10.00` shortfalls). |
| **Manual Top-Up Offer Integration** | **In Scope** | Optional `target_offer` selector in Teacher Finance `ManualTopUpForm` to auto-fulfill offline package sales atomically. |
| **FEFO Booking & Lifecycle** | **In Scope** | Auto-select soonest-expiring package on `Book a Lesson` (with override selector if >1 source matches), plus full `complete`, `cancel`, `expire`, `dispute`, and `waive_penalty` support. |
| **Clawback, Expiry & Fault-Aware Grace** | **In Scope** | Mid-package cancellation with regular-rate clawback (blocking `$0.00`-refund self-cancel), 7-day post-expiry grace (one-shot for student cancel, repeatable for teacher fault/waiver), 7-day expiry reminder, and 30-day automatic forfeit. |
| **Legal Terms `2026.2`** | **In Scope** | Updated `docs/legal/terms-of-service.md` and `TERMS_CURRENT_VERSION = "2026.2"` covering package expiry, grace, and discount clawback. |
| **Chat Custom Offer Cards (PR 5)** | **Deferred (V1.5)** | Keep `chat.Message.MessageType.SYSTEM_EVENT` metadata convention clean; UI composer/card deferred to V1.5. |
| **Courses, Group Classes, Family Pools** | **Deferred (V2)** | Preserve `lesson_format="ONE_ON_ONE"` field and keep `StudentPackage` strictly 1-to-1 student-owned. |

---

## 3. App Placement & Domain Data Model

### 3.1 App Seam: New `packages` App
Introduce a dedicated `packages` Django app alongside `wallet`, `payments`, `booking`, and `portfolio`:
- `packages`: Owns `PackageOffer`, `StudentPackage`, `StudentPackageExpiryLog`, catalog pricing helpers, purchase/auto-fulfill orchestration, clawback cancellation, expiry/grace/forfeit services, Celery tasks, student `My Packages` views, and teacher `Packages` dashboard views.
- `wallet`: Remains payment-method and product-catalog agnostic; owns `Wallet.package_balance`, `LedgerEntry.package_after`, package balance primitives (`lock_package_funds`, `consume_package_funds`, `release_package_funds`, `waive_package_funds`, `forfeit_package_funds`), and reconciliation (`reconcile_wallet_balances`, `repair_wallet_cache`).
- `payments`: Owns `Order` (`order_purpose`, `target_offer`, `target_lesson_option`, `locked_checkout_snapshot`), `Payment`, and `mark_payment_successful()` coordination with `packages.services.fulfill_package_order()`.
- `booking`: Owns `Booking.student_package`, slot reservation (`create_booking_with_hold`), scheduling horizon checks, and settlement routing (`settle_booking`, `waive_penalty`).

### 3.2 Entity-Relationship Diagram

```mermaid
erDiagram
    Tenant ||--o{ PackageOffer : publishes
    TeacherProfile ||--o{ PackageOffer : configures
    PackageOffer }o--o{ User : "eligible_students (PRIVATE)"
    Tenant ||--o{ StudentPackage : owns
    User ||--o{ StudentPackage : purchases
    TeacherProfile ||--o{ StudentPackage : fulfills
    PackageOffer ||--o{ StudentPackage : "source_offer (PROTECT)"
    StudentPackage ||--o{ StudentPackageExpiryLog : audits
    PackageOffer ||--o{ Order : "target_offer (PROTECT)"
    Order |o--o| StudentPackage : "source_order (PROTECT)"
    StudentPackage ||--o{ Booking : "student_package (PROTECT)"
    Wallet ||--o{ LedgerEntry : logs
```

### 3.3 Model Definitions & Database Constraints

#### 1. `packages.PackageOffer`
Catalog definition for multi-lesson packages (strictly `lesson_count >= 2` across both `STANDARD` and `CUSTOM` offers; 1-lesson storefront cards always use Single-Lesson Checkout rather than `PackageOffer`).
- `tenant`: `ForeignKey("accounts.Tenant", on_delete=models.PROTECT, related_name="package_offers")`
- `teacher`: `ForeignKey("portfolio.TeacherProfile", on_delete=models.PROTECT, related_name="package_offers")`
- `title`: `CharField(max_length=120)` (e.g., `"5-Lesson Pack (50 min)"`)
- `description`: `TextField(max_length=500, blank=True, default="")`
- `offer_kind`: `CharField(max_length=16, choices=[("STANDARD", "Standard"), ("CUSTOM", "Custom")], default="CUSTOM")`
- `lesson_format`: `CharField(max_length=20, choices=[("ONE_ON_ONE", "1-on-1")], default="ONE_ON_ONE")` *(V2 hook)*
- `duration_minutes`: `PositiveSmallIntegerField(choices=[(25, "25 min"), (50, "50 min")])`
- `lesson_count`: `PositiveSmallIntegerField(validators=[MinValueValidator(2), MaxValueValidator(100)])`
- `pricing_mode`: `CharField(max_length=20, choices=[("DISCOUNT_PERCENT", "Discount Percent"), ("FIXED_PRICE", "Fixed Total Price")], default="DISCOUNT_PERCENT")`
- `discount_percent`: `DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)` *(Valid range `0.00` to `90.00` when `DISCOUNT_PERCENT`)*
- `fixed_total_price`: `DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)` *(Required when `FIXED_PRICE`; must satisfy `1.00 <= fixed_total_price <= lesson_count * base_rate`)*
- `validity_days`: `PositiveIntegerField(null=True, blank=True)` *(Nullable = never expires; when set, `1 <= validity_days <= 365`)*
- `visibility`: `CharField(max_length=16, choices=[("PUBLIC", "Public"), ("PRIVATE", "Private")], default="PUBLIC")`
- `eligible_students`: `ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="private_package_offers")` *(Used strictly when `visibility == "PRIVATE"`)*
- `is_active`: `BooleanField(default=True)` *(Archiving sets `False`; offers are never hard-deleted)*
- `sort_order`: `PositiveSmallIntegerField(default=100)`
- `created_at` / `updated_at`: `DateTimeField`

*Database Constraints*:
- `UniqueConstraint(fields=["tenant", "offer_kind", "duration_minutes", "lesson_count"], condition=models.Q(offer_kind="STANDARD"), name="unique_standard_package_offer_per_tenant")`
- `CheckConstraint(condition=models.Q(lesson_count__gte=2), name="package_offer_min_two_lessons")`
- `CheckConstraint(condition=models.Q(duration_minutes__in=[25, 50]), name="package_offer_valid_duration")`
- `CheckConstraint(condition=models.Q(discount_percent__isnull=True) | (models.Q(discount_percent__gte=Decimal("0.00")) & models.Q(discount_percent__lte=Decimal("90.00"))), name="package_offer_discount_bounds")`
- `CheckConstraint(condition=models.Q(fixed_total_price__isnull=True) | models.Q(fixed_total_price__gte=Decimal("1.00")), name="package_offer_fixed_price_min_dollar")`
- `CheckConstraint(condition=models.Q(validity_days__isnull=True) | (models.Q(validity_days__gte=1) & models.Q(validity_days__lte=365)), name="package_offer_validity_bounds")`

#### 2. `packages.StudentPackage`
Immutable financial contract created when a student purchases a `PackageOffer`.
- `tenant`: `ForeignKey("accounts.Tenant", on_delete=models.PROTECT, related_name="student_packages")`
- `student`: `ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="student_packages")`
- `teacher`: `ForeignKey("portfolio.TeacherProfile", on_delete=models.PROTECT, related_name="student_packages")`
- `source_offer`: `ForeignKey(PackageOffer, on_delete=models.PROTECT, related_name="purchased_packages")`
- `source_order`: `ForeignKey("payments.Order", on_delete=models.PROTECT, null=True, blank=True, related_name="purchased_packages")`
- **Immutable Purchase Snapshots**:
  - `title`: `CharField(max_length=120)`
  - `lesson_format`: `CharField(max_length=20, default="ONE_ON_ONE")`
  - `duration_minutes`: `PositiveSmallIntegerField()`
  - `currency`: `CharField(max_length=3, default="USD")`
  - `total_credits`: `PositiveSmallIntegerField()`
  - `total_paid`: `DecimalField(max_digits=12, decimal_places=2)` *(Must be `>= Decimal("1.00")`)*
  - `regular_unit_price_snapshot`: `DecimalField(max_digits=10, decimal_places=2)` *(Always `>= ROUND_DOWN(total_paid / total_credits, 2)`)*
- **Tracked Usage & Financial Counters**:
  - `used_credits`: `PositiveSmallIntegerField(default=0)` *(Completed, late-cancelled, or student-absent lessons)*
  - `reserved_credits`: `PositiveSmallIntegerField(default=0)` *(Active `PENDING`, `CONFIRMED`, or `DISPUTING` bookings)*
  - `recognized_amount`: `DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))` *(Consumed via `PACKAGE_CONSUME`)*
  - `reserved_amount`: `DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))` *(Exact sum of `Booking.held_amount` on open `RESERVED` bookings for this package)*
  - `clawback_consumed_amount`: `DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))` *(Consumed via `PACKAGE_CLAWBACK`)*
  - `refunded_amount`: `DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))` *(Released to `available_balance` via `PACKAGE_RELEASE`)*
  - `forfeited_amount`: `DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))` *(Settled via `PACKAGE_EXPIRE_FORFEIT`)*
- **Status & Expiry Lifecycle**:
  - `status`: `CharField(max_length=24, choices=Status.choices, default="ACTIVE")` (`ACTIVE`, `EXHAUSTED`, `EXPIRED`, `CANCELLED_REFUNDED`)
  - `purchased_at`: `DateTimeField(auto_now_add=True)`
  - `expires_at`: `DateTimeField(null=True, blank=True)`
  - `grace_expires_at`: `DateTimeField(null=True, blank=True)`
  - `student_grace_used`: `BooleanField(default=False)`
  - `expiry_warning_sent_at`: `DateTimeField(null=True, blank=True)`
  - `cancelled_at`: `DateTimeField(null=True, blank=True)`
  - `forfeited_at`: `DateTimeField(null=True, blank=True)`
  - `updated_at`: `DateTimeField(auto_now=True)`

*Computed Properties*:
- `available_credits = total_credits - used_credits - reserved_credits`
- `remaining_value = total_paid - recognized_amount - clawback_consumed_amount - refunded_amount - forfeited_amount`
- `effective_expires_at = max(expires_at, grace_expires_at)` (when either is set, ignoring `None` appropriately: if `expires_at is None`, never expires)

*Database Constraints*:
- `UniqueConstraint(fields=["source_order"], condition=models.Q(source_order__isnull=False), name="unique_student_package_per_source_order")` *(guarantees at most 1 `StudentPackage` is ever minted per `Order`, even across retries)*
- `CheckConstraint(condition=models.Q(total_paid__gte=Decimal("1.00")), name="student_package_total_paid_min")`
- `CheckConstraint(condition=models.Q(used_credits__gte=0) & models.Q(reserved_credits__gte=0) & models.Q(used_credits__lte=models.F("total_credits")) & models.Q(reserved_credits__lte=models.F("total_credits")), name="student_package_credit_bounds")`
- `CheckConstraint(condition=models.Q(used_credits__lte=models.F("total_credits") - models.F("reserved_credits")), name="student_package_used_plus_reserved_lte_total")`
- `CheckConstraint(condition=models.Q(recognized_amount__gte=Decimal("0.00")) & models.Q(reserved_amount__gte=Decimal("0.00")) & models.Q(clawback_consumed_amount__gte=Decimal("0.00")) & models.Q(refunded_amount__gte=Decimal("0.00")) & models.Q(forfeited_amount__gte=Decimal("0.00")), name="student_package_amounts_non_negative")`
- `CheckConstraint(condition=(models.F("recognized_amount") + models.F("reserved_amount") + models.F("clawback_consumed_amount") + models.F("refunded_amount") + models.F("forfeited_amount") <= models.F("total_paid")), name="student_package_value_conservation")` *(Written cleanly in Django `Q(recognized_amount__lte=...)` / expression syntax)*

#### 3. `packages.StudentPackageExpiryLog`
Audit trail for every teacher **Extend Expiry** action:
- `package`: `ForeignKey(StudentPackage, on_delete=models.PROTECT, related_name="expiry_logs")`
- `actor`: `ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="package_expiry_extensions")`
- `previous_expires_at`: `DateTimeField(null=True, blank=True)`
- `new_expires_at`: `DateTimeField()`
- `reason`: `CharField(max_length=255)`
- `created_at`: `DateTimeField(auto_now_add=True)`

#### 4. Updates to `wallet.Wallet` & `wallet.LedgerEntry`
- **`Wallet`**:
  - Add `package_balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))`
  - Update `@property available_balance`: `return self.settled_balance - self.reserved_balance - self.package_balance`
  - Add `CheckConstraint(condition=models.Q(package_balance__gte=Decimal("0.00")), name="wallet_package_balance_non_negative")`
  - Replace `wallet_settled_gte_reserved` with `CheckConstraint(condition=models.Q(settled_balance__gte=models.F("reserved_balance") + models.F("package_balance")), name="wallet_settled_gte_reserved_plus_package")`
- **`LedgerEntry`**:
  - Add `package_after = models.DecimalField(max_digits=12, decimal_places=2, db_default=Decimal("0.00"), default=Decimal("0.00"))` *(Uses Django 6 `db_default` so PostgreSQL performs a metadata-only DDL `ALTER TABLE` without touching historical rows or tripping `trg_immutable_ledger_entry`)*
  - Add 6 `EntryType` choices (`max_length=24` already accommodates `"PACKAGE_EXPIRE_FORFEIT"` = 22 chars):
    - `PACKAGE_LOCK` (`"Package Purchase Lock"`)
    - `PACKAGE_CONSUME` (`"Package Lesson Settlement"`)
    - `PACKAGE_CLAWBACK` (`"Package Discount Clawback"`)
    - `PACKAGE_RELEASE` (`"Package Cancellation Release"`)
    - `PACKAGE_WAIVER` (`"Package Penalty Waiver"`)
    - `PACKAGE_EXPIRE_FORFEIT` (`"Expired Package Settlement"`)

#### 5. Updates to `payments.Order`
- Add `order_purpose = models.CharField(max_length=24, choices=[("WALLET_TOPUP", "Wallet Top-Up"), ("PACKAGE_CHECKOUT", "Package Checkout"), ("SINGLE_LESSON_TOPUP", "Single-Lesson Checkout")], default="WALLET_TOPUP")`
- Add `target_offer = models.ForeignKey("packages.PackageOffer", on_delete=models.PROTECT, null=True, blank=True, related_name="checkout_orders")`
- Add `target_lesson_option = models.CharField(max_length=20, blank=True, default="")` *(e.g. `"trial"`, `"regular_25"`, `"regular_50"` for `SINGLE_LESSON_TOPUP`)*
- Add `locked_checkout_snapshot = models.JSONField(default=dict, blank=True)` *(Stores `offer_id`, `title`, `lesson_format`, `duration_minutes`, `lesson_count`, `total_price`, `regular_unit_price`, `validity_days`, `currency`, `prior_available_balance`, `expected_shortfall`, `pricing_mode`, `discount_percent`, `captured_at`)*
- Update `Order.clean()`:
  - If `order_purpose == "WALLET_TOPUP"`: enforce `self.amount >= self.tenant.min_topup_amount` (preserving existing behavior).
  - If `order_purpose in ("PACKAGE_CHECKOUT", "SINGLE_LESSON_TOPUP")`: bypass `tenant.min_topup_amount`; require `self.amount >= Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))` (`$1.00`). When a hybrid checkout has `0 < shortfall < DUST_THRESHOLD` (e.g., `$0.50`), the checkout service floors `Order.amount = max(shortfall, DUST_THRESHOLD)` (`$1.00`) by default (while still offering the `$20.00` quick-fill option) so `Order.clean()` passes and the sub-dollar remainder stays safely in `Wallet.available_balance`.

#### 6. Updates to `booking.Booking`
- Add `student_package = models.ForeignKey("packages.StudentPackage", on_delete=models.PROTECT, null=True, blank=True, related_name="bookings")`

---

## 4. Pricing Math, Penny Rounding, Clawback & Accounting Equations

### 4.1 `PackageOffer` Price Resolution
Let `base_rate` be `teacher.lesson_price` (for `duration_minutes == 50`) or `teacher.lesson_price_25` (for `duration_minutes == 25`):
- **Validation**: A purchasable offer requires `base_rate is not None and base_rate > Decimal("0.00")`.
- **`DISCOUNT_PERCENT` mode**:
  1. `unit_price = (base_rate * (Decimal("100.00") - discount_percent) / Decimal("100.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`
  2. `total_price = (unit_price * lesson_count).quantize(Decimal("0.01"))`
  - *Why unit-first*: Guarantees the storefront's primary anchor (`$unit_price / lesson`) multiplied by `lesson_count` equals the exact total checkout price underneath (`$18.05 × 5 = $90.25`) with zero rounding discrepancy.
- **`FIXED_PRICE` mode**:
  1. `total_price = fixed_total_price`
  2. Display unit price: `ROUND_DOWN(total_price / lesson_count, 2)` (prefixed with `~` in UI if `total_price % lesson_count != 0`).
  3. Validation: `Decimal("1.00") <= fixed_total_price <= lesson_count * base_rate`.
- **Minimum Total Price Bound**: Regardless of mode, resolved `total_price >= Decimal("1.00")` (matching `DUST_THRESHOLD`) so `PACKAGE_LOCK` can never violate `ledger_entry_amount_positive`.

### 4.2 Self-Healing Penny Rounding (`held_amount` Allocation)
Under `Wallet -> StudentPackage` lock inside `create_booking_with_hold`:
- Let `per_session_floor = (pkg.total_paid / pkg.total_credits).quantize(Decimal("0.01"), rounding=ROUND_DOWN)`.
- **If taking the last open credit** (`pkg.used_credits + pkg.reserved_credits == pkg.total_credits - 1`):
  ```python
  held_amount = (
      pkg.total_paid
      - pkg.recognized_amount
      - pkg.clawback_consumed_amount
      - pkg.refunded_amount
      - pkg.forfeited_amount
      - pkg.reserved_amount
  )
  ```
- **Otherwise**:
  ```python
  held_amount = per_session_floor
  ```
- **Invariant proof**: Only when `total_credits - 1` credits are already accounted for (`used + reserved`) does the allocation absorb the exact remaining unallocated cents. Whether bookings are completed or cancelled in any arbitrary order, at most one credit ever carries the remainder cents, `held_amount` always stays in `[per_session_floor, per_session_floor + remainder]`, and final cumulative consumed value equals `total_paid` to the exact penny.

### 4.3 `LedgerEntry` Balance Impact & Idempotency Matrix

| `EntryType` | `settled_balance` | `reserved_balance` | `package_balance` | `available_balance` | Idempotency Key Pattern | Triggering Action |
| :--- | :---: | :---: | :---: | :---: | :--- | :--- |
| `CREDIT` / `WAIVER` / `ADJUSTMENT_CREDIT` | `+amount` | `0` | `0` | `+amount` | Existing (`payment:{id}:credit`, `booking:{id}:waiver`, `adjust_{id}:{uuid}`) | Top-up, wallet waiver, admin credit |
| `RESERVE` | `0` | `+amount` | `0` | `-amount` | `tenant:{t_id}:booking:{b_id}:reserve` | Non-package `Booking` hold placed |
| `RELEASE` | `0` | `-amount` | `0` | `+amount` | `tenant:{t_id}:booking:{b_id}:settle` | Non-package `Booking` hold released |
| `CONSUME` | `-amount` | `-amount` | `0` | `0` | `tenant:{t_id}:booking:{b_id}:settle` | Non-package `Booking` consumed |
| `PAYOUT_HOLD` | `0` | `+amount` | `0` | `-amount` | `tenant:{t_id}:payout:{p_id}:hold` | Student confirms Refund Request |
| `PAYOUT_RELEASE` | `0` | `-amount` | `0` | `+amount` | `tenant:{t_id}:payout:{p_id}:release` | Student cancels / teacher rejects payout |
| `PAYOUT_SETTLE` | `-amount` | `-amount` | `0` | `0` | `tenant:{t_id}:payout:{p_id}:settle` | Teacher completes payout transfer |
| `ADJUSTMENT_DEBIT` | `-amount` | `0` | `0` | `-amount` | `tenant_{t_id}:adjust_{w_id}:{uuid}` | Admin debit |
| `PACKAGE_LOCK` | `0` | `0` | `+amount` | `-amount` | `tenant:{t_id}:package:{pkg_id}:lock` | Purchase `StudentPackage` from `available_balance` |
| `PACKAGE_CONSUME` | `-amount` | `0` | `-amount` | `0` | `tenant:{t_id}:booking:{b_id}:settle` | Package `Booking` settled as `COMPLETED` / `LATE_CANCEL` / `STUDENT_ABSENT` / `DISPUTE_TEACHER_FAVOR` |
| `PACKAGE_WAIVER` | `+amount` | `0` | `+amount` | `0` | `tenant:{t_id}:booking:{b_id}:waiver` | Teacher waives `LATE_CANCEL` / `STUDENT_ABSENT` on package `Booking` |
| `PACKAGE_CLAWBACK` | `-amount` | `0` | `-amount` | `0` | `tenant:{t_id}:package:{pkg_id}:clawback` | Mid-package cancellation regular-rate clawback |
| `PACKAGE_RELEASE` | `0` | `0` | `-amount` | `+amount` | `tenant:{t_id}:package:{pkg_id}:release` | Mid-package cancellation refundable remainder released to `available_balance` |
| `PACKAGE_EXPIRE_FORFEIT` | `-amount` | `0` | `-amount` | `0` | `tenant:{t_id}:package:{pkg_id}:forfeit` | Automated settlement 30 days after final expiry/grace |

*(Note: Package `Booking` creation and timely release update `StudentPackage.reserved_credits` / `reserved_amount` and `Booking.payment_status` without mutating `Wallet.reserved_balance` or `Wallet.package_balance`, keeping `Wallet.reserved_balance` strictly for non-package cash holds and `Payout` holds.)*

### 4.4 Mid-Package Cancellation & Discount Clawback Formula
Permitted **only** when:
1. `pkg.status == StudentPackage.Status.ACTIVE`
2. `pkg.expires_at is None or now < pkg.expires_at` *(strictly prohibits cashing out expired packages or post-expiry grace windows)*
3. `pkg.reserved_credits == 0` *(zero `PENDING`, `CONFIRMED`, or `DISPUTING` bookings on this package)*

Under `Wallet -> StudentPackage` lock:
```python
remaining_value = pkg.remaining_value  # total_paid - recognized - clawback - refunded - forfeited
used_at_regular = (Decimal(pkg.used_credits) * pkg.regular_unit_price_snapshot).quantize(Decimal("0.01"))
refund_amount = max(Decimal("0.00"), pkg.total_paid - used_at_regular)
refund_amount = min(refund_amount, remaining_value)  # safety cap
clawback_amount = remaining_value - refund_amount
```
- **Zero-Refund Self-Cancel Guard**: If `refund_amount <= Decimal("0.00")`, **reject cancellation** (`ZeroRefundCancellationError` / HTTP 400) so a student never accidentally forfeits usable remaining credits for `$0.00` cash back.
- **Ledger Emission Guard**:
  - Emit `PACKAGE_CLAWBACK` (`amount=clawback_amount`) **only if** `clawback_amount > Decimal("0.00")`.
  - Emit `PACKAGE_RELEASE` (`amount=refund_amount`) **only if** `refund_amount > Decimal("0.00")`.
  - Update `pkg.clawback_consumed_amount += clawback_amount`, `pkg.refunded_amount += refund_amount`, `pkg.status = CANCELLED_REFUNDED`, `pkg.cancelled_at = now`.

### 4.5 Reconciliation Invariants (`reconcile_wallet_balances` & `repair_wallet_cache`)
1. **Ledger-to-Wallet Invariant**:
   - `wallet.settled_balance == SUM(settled increments) - SUM(settled decrements)`
   - `wallet.reserved_balance == SUM(reserved increments) - SUM(reserved decrements)`
   - `wallet.package_balance == SUM(PACKAGE_LOCK + PACKAGE_WAIVER) - SUM(PACKAGE_CONSUME + PACKAGE_CLAWBACK + PACKAGE_RELEASE + PACKAGE_EXPIRE_FORFEIT)`
   - `wallet.available_balance >= Decimal("0.00")`
2. **Wallet-to-Package Cross-Table Invariant** (checked in `audit_wallet` & `reconcile_wallet_balances`):
   - `wallet.package_balance == SUM(StudentPackage.remaining_value for tenant=wallet.tenant, student=wallet.user)`
   - Every `StudentPackage`: `reserved_credits == COUNT(Booking where student_package=pkg and payment_status=RESERVED)` and `reserved_amount == SUM(Booking.held_amount where student_package=pkg and payment_status=RESERVED)`.

---

## 5. State Machines & Lifecycle Workflows

### 5.1 `StudentPackage` State Machine

```mermaid
stateDiagram-v2
    [*] --> ACTIVE : Purchase / Auto-Fulfill (PACKAGE_LOCK)
    ACTIVE --> EXHAUSTED : used_credits == total_credits (0 remaining)
    EXHAUSTED --> ACTIVE : waive_penalty restores 1 credit (PACKAGE_WAIVER)
    ACTIVE --> CANCELLED_REFUNDED : Student Cancel Package (refund > 0, 0 reserved)
    ACTIVE --> EXPIRED : now >= effective_expires_at (Celery sweep)
    EXPIRED --> ACTIVE : Teacher Extend Expiry OR Post-Expiry Grace Triggered
    EXPIRED --> EXHAUSTED : Final reserved_credits complete (0 remaining)
    EXPIRED --> EXPIRED : 30d after max(expires_at, grace_expires_at) & reserved_credits==0 -> PACKAGE_EXPIRE_FORFEIT
```

*(Note: `EXPIRED` packages keep `forfeited_at = None` during the 30-day window so teachers can still extend expiry; once `PACKAGE_EXPIRE_FORFEIT` runs, `forfeited_at = now` and `forfeited_amount = remaining_value`, permanently closing the contract against `waive_penalty` or extension.)*

### 5.2 Hybrid Checkout & Atomic Auto-Fulfill Flow

```mermaid
flowchart TD
    A["Student Clicks Package / Single-Lesson Card"] --> B{"tenant.payments_enabled\n& booking_complete?"}
    B -- No --> B_Err["Storefront shows standard rates only"]
    B -- Yes --> C{"Terms 2026.2\naccepted?"}
    C -- No --> C_Modal["Show Terms 2026.2 Modal"]
    C -- Yes --> D{"Wallet\nis_frozen?"}
    D -- Yes --> D_Err["403: Wallet is frozen"]
    D -- No --> E{"available_balance\n>= total_price?"}
    E -- "Yes (Package)" --> F["1-Click Purchase under Wallet Lock:\nPACKAGE_LOCK -> Create StudentPackage"]
    E -- "Yes (Single Lesson)" --> G["Redirect to Book a Lesson\nwith option pre-selected"]
    E -- "No (Shortfall > 0)" --> H{"Active PENDING\nOrder exists?"}
    H -- "Claimed or Verifying" --> H_Err["409: Finish active payment/claim first"]
    H -- "Unclaimed & Unpaid" --> I["Auto-cancel stale Order -> Create new Order\n(amount = max(shortfall, $1.00 DUST_THRESHOLD);\noffer $20 chip if shortfall < $10)"]
    I --> J["Student pays USDT BEP-20\n(Sweeper / TXID / Teacher Review)"]
    J --> K["mark_payment_successful()\nOrder -> Payment -> Wallet lock"]
    K --> L{"order_purpose"}
    L -- "PACKAGE_CHECKOUT &\nwithin expires_at + 24h grace &\nnot frozen &\navailable_balance >= locked_total_price" --> M["Atomic CREDIT (silent) + PACKAGE_LOCK\n-> Create StudentPackage\n-> Single unified WS + Notification + Email"]
    L -- "PACKAGE_CHECKOUT\n(late >48h, frozen, or shortfall spent)" --> N["Keep CREDIT in available_balance\n-> Notify package_fallback"]
    L -- "SINGLE_LESSON_TOPUP" --> O["CREDIT to available_balance\n-> Notify single_lesson_ready + book URL"]
```

**Checkout Authorization Guards**:
- **`PRIVATE` `PackageOffer` Access Control**: Every package detail, wallet-purchase, and checkout-order initiation endpoint MUST assert `offer.is_active`, `offer.tenant == tenant`, and `(offer.visibility == "PUBLIC" or offer.eligible_students.filter(pk=student.pk).exists())`, returning HTTP **`404 Not Found`** when unauthorized or inactive to prevent `PackageOffer` ID enumeration.
- **`SINGLE_LESSON_TOPUP` Trial Eligibility Guard**: When initiating `SINGLE_LESSON_TOPUP`, validate `target_lesson_option in ("trial", "regular_25", "regular_50")`. When `target_lesson_option == "trial"`, enforce `teacher.offers_trial`, `teacher.trial_price is not None and teacher.trial_price > Decimal("0.00")`, and `is_trial_eligible(teacher, student)` at order creation so ineligible students cannot use `"trial"` to bypass the `$20.00` `WALLET_TOPUP` minimum.

**Unified Event Suppression Rule (`mark_payment_successful`)**:
- Pass `emit_ws_event=False` into `credit_wallet()` during `mark_payment_successful()` when `order_purpose == "PACKAGE_CHECKOUT"` is eligible to attempt Auto-Fulfill.
- **If Auto-Fulfill succeeds**: emit a **single** post-lock `wallet_balance_updated` WS frame (showing the final `available_balance`, `package_balance`, `settled_balance` with zero flicker), a **single** `topup_status_updated` WS frame (`fulfillment_outcome="package_activated"`, `student_package_id`, `redirect_url`), a **single** unified in-app notification (*"Deposit verified & your [Title] package is active"*), and a **single** unified receipt email.
- **If Auto-Fulfill falls back** (`package_fallback`): emit the standard `wallet_balance_updated`, `topup_status_updated` (`fulfillment_outcome="package_fallback"`), notification, and email explaining the deposit was credited to `available_balance` and why auto-activation did not run.

**`CEILING_THRESHOLD` & `FIRST_DEPOSIT` Consistency**:
- In `_evaluate_matched_usdt_review_reason()`, `BELOW_MINIMUM` (`< tenant.min_topup_amount`) is skipped ONLY when `order.order_purpose in ("PACKAGE_CHECKOUT", "SINGLE_LESSON_TOPUP")` (still enforcing `DUST_THRESHOLD = $1.00`).
- `FIRST_DEPOSIT` and `ABOVE_CEILING` (`> $150.00`) remain active uniformly for all `Order` purposes so first-time depositors and high-value transfers still route to `NEEDS_REVIEW` for 1-click teacher approval when `AUTO_CREDIT_ENABLED = True`.

### 5.3 Booking Lifecycle, Horizon Cap & Fault-Aware Grace

1. **Booking Creation (`create_booking_with_hold`)**:
   - `book_slot` accepts optional `student_package_id` (plus `lesson_option`). If `lesson_option in ("regular_25", "regular_50")`:
     - If `student_package_id` is explicitly `"wallet"`: skip packages and reserve from `Wallet.available_balance` (`RESERVE`) as today.
     - If `student_package_id` is provided: validate ownership, `duration_minutes`, `status == ACTIVE`, `available_credits > 0`.
     - If omitted: **FEFO auto-selection** picks the active matching `StudentPackage` ordered by `F("expires_at").asc(nulls_last=True), "purchased_at", "id"` (and if none exists, falls back to `Wallet.available_balance`).
   - **Expiry & Horizon Validation** (under `Wallet -> StudentPackage` lock):
     - If `pkg.expires_at is not None`:
       - Compute `deadline = max(pkg.expires_at, pkg.grace_expires_at) if pkg.grace_expires_at else pkg.expires_at`.
       - Require `now < deadline`.
       - **Horizon cap**: If `pkg.grace_expires_at and now >= pkg.expires_at` (currently in post-expiry grace), require `start_at <= pkg.grace_expires_at`; otherwise (normal unexpired window), require `start_at <= pkg.expires_at + timedelta(days=settings.PACKAGE_BOOKING_HORIZON_DAYS)` (default `7` days).
   - **Hold Mutation**: Increment `pkg.reserved_credits += 1`, `pkg.reserved_amount += held_amount`, set `booking.student_package = pkg`, `booking.payment_status = RESERVED`, `booking.held_amount = held_amount` (NO `Wallet.reserved_balance` change and NO `LedgerEntry`).

2. **Terminal Settlement (`settle_booking`)**:
   - **When `booking.student_package_id is None`**: unchanged (`RESERVE` -> `RELEASE` / `CONSUME`).
   - **When `booking.student_package_id is not None`**:
     - Lock `TeacherProfile -> Booking -> Wallet -> StudentPackage`.
     - **If `action == "consume"`** (`COMPLETED`, `LATE_CANCEL`, `STUDENT_ABSENT`, `DISPUTE_TEACHER_FAVOR`):
       - Decrement `pkg.reserved_credits -= 1`, `pkg.reserved_amount -= amount`.
       - Increment `pkg.used_credits += 1`, `pkg.recognized_amount += amount`.
       - If `pkg.used_credits == pkg.total_credits` and `pkg.reserved_credits == 0`: set `pkg.status = EXHAUSTED` (applies cleanly to both `ACTIVE -> EXHAUSTED` and `EXPIRED -> EXHAUSTED`).
       - Decrement `wallet.settled_balance -= amount` and `wallet.package_balance -= amount`.
       - Create `LedgerEntry(entry_type=PACKAGE_CONSUME, amount=amount, ...)`.
     - **If `action == "release"`** (`STUDENT_CANCELLED`, `TEACHER_CANCELLED`, `TEACHER_DECLINED`, `EXPIRED_PENDING`, `NOT_HELD_TEACHER_FAULT`, `DISPUTE_STUDENT_FAVOR`, `DISPUTE_EXPIRED`):
       - Decrement `pkg.reserved_credits -= 1`, `pkg.reserved_amount -= amount`.
       - Set `booking.payment_status = RELEASED`, `booking.settlement_reason = reason` (NO `LedgerEntry`).
       - **Post-Expiry Grace Logic** (if `pkg.expires_at is not None and now >= pkg.expires_at and pkg.forfeited_at is None`):
         - `grace_deadline = now + timedelta(days=settings.PACKAGE_POST_EXPIRY_GRACE_DAYS)` (default `7`).
         - **If `reason == STUDENT_CANCELLED`** (student-initiated >24h cancel):
           - If `not pkg.student_grace_used`: set `pkg.student_grace_used = True`, `pkg.grace_expires_at = grace_deadline`, `pkg.status = ACTIVE`.
           - Else if `pkg.grace_expires_at and now < pkg.grace_expires_at`: leave existing `pkg.grace_expires_at` unchanged (`pkg.status = ACTIVE` if `EXPIRED`), **never extending** it.
           - Else: leave `pkg.status = EXPIRED` (credit returned to expired package, no new grace window—kills infinite loops).
         - **If teacher-caused release** (`TEACHER_CANCELLED`, `TEACHER_DECLINED`, `EXPIRED_PENDING`, `NOT_HELD_TEACHER_FAULT`, `DISPUTE_STUDENT_FAVOR`, `DISPUTE_EXPIRED`):
           - Always set `pkg.grace_expires_at = max(pkg.grace_expires_at, grace_deadline) if pkg.grace_expires_at else grace_deadline` and `pkg.status = ACTIVE` (does NOT consume `student_grace_used`).

3. **Penalty Waiver (`waive_penalty`)**:
   - Strictly asserts `booking.settlement_reason in (LATE_CANCEL, STUDENT_ABSENT)` and `booking.payment_status == CONSUMED`.
   - If `booking.student_package_id is not None`:
     - Lock `TeacherProfile -> Booking -> Wallet -> StudentPackage`.
     - Reject with `ValidationError` if `pkg.status == CANCELLED_REFUNDED` or `pkg.forfeited_at is not None`.
     - Decrement `pkg.used_credits -= 1`, `pkg.recognized_amount -= amount`.
     - Increment `wallet.settled_balance += amount`, `wallet.package_balance += amount`.
     - Emit `LedgerEntry(entry_type=PACKAGE_WAIVER, amount=amount, idempotency_key=f"tenant:{tenant.id}:booking:{booking.id}:waiver")`.
     - Reactivation rules (two independent checks):
       - If `pkg.status == EXHAUSTED`: set `pkg.status = ACTIVE`.
       - Independently, if `pkg.expires_at is not None and now >= pkg.expires_at`: set `pkg.grace_expires_at = max(pkg.grace_expires_at, now + 7d) if pkg.grace_expires_at else now + 7d` and ensure `pkg.status = ACTIVE` (covering packages that were already `EXPIRED` with unused credits when a past penalty is waived).

4. **Extend Package Expiry (`extend_package_expiry`)**:
   - Under `Wallet -> StudentPackage` lock:
     - Reject (`ValidationError`) if `pkg.status in (CANCELLED_REFUNDED, EXHAUSTED)`, `pkg.forfeited_at is not None`, or `pkg.expires_at is None`.
     - Require `new_expires_at > now` and a non-empty `reason` (`<= 255` chars).
     - Record `previous_expires_at = pkg.expires_at`, set `pkg.expires_at = new_expires_at`, reset `pkg.expiry_warning_sent_at = None` (so a fresh 7-day warning triggers for the new deadline), clear `pkg.grace_expires_at = None` if `pkg.grace_expires_at is not None and pkg.grace_expires_at <= new_expires_at`, transition `EXPIRED -> ACTIVE`, and insert `StudentPackageExpiryLog`.

---

## 6. Concurrency, Lock Hierarchy & Edge-Case Matrix

### 6.1 Global Acyclic Lock Hierarchy
Every service transaction MUST acquire locks strictly in this partial order:
> **`TeacherProfile` -> `Order` -> `Payment` -> `Booking` -> `Wallet` -> `StudentPackage` -> `Payout`**

| Operation | Exact Lock Sequence |
| :--- | :--- |
| `create_booking_with_hold` | `TeacherProfile` -> *(insert `Booking`)* -> `Wallet` -> `StudentPackage` *(re-checks `status == ACTIVE`, `available_credits`, deadline)* |
| `settle_booking` / `waive_penalty` | `TeacherProfile` -> `Booking` -> `Wallet` -> `StudentPackage` |
| `purchase_package_from_wallet` | `Wallet` -> *(create `StudentPackage`)* |
| `mark_payment_successful` + Auto-Fulfill | `Order` -> `Payment` -> `Wallet` -> *(create `StudentPackage`)* |
| `cancel_package` (Clawback) | `Wallet` -> `StudentPackage` *(checks `reserved_credits == 0`; NEVER locks `Booking`)* |
| `extend_package_expiry` | `Wallet` -> `StudentPackage` |
| `expire_packages` / `forfeit_expired_packages` | `Wallet` -> `StudentPackage` |
| Payout flows (`verify_and_reserve`, `settle`, etc.) | `Wallet` -> `Payout` |

### 6.2 Edge-Case Resolution Matrix

| Edge Case / Race Scenario | Mechanism & Outcome |
| :--- | :--- |
| **Concurrent Last-Credit Bookings** | `Wallet -> StudentPackage` lock serializes both requests; first booking decrements `available_credits` to `0`, second fails with `InsufficientPackageCreditsError` and rolls back uncommitted `Booking`. |
| **Simultaneous `book_slot` vs `cancel_package`** | `book_slot` locks `TeacherProfile`, inserts `Booking`, waits on `Wallet`. `cancel_package` holds `Wallet -> StudentPackage`, sees `reserved_credits == 0`, transitions package to `CANCELLED_REFUNDED` and commits. `book_slot` acquires `Wallet -> StudentPackage`, sees `status != ACTIVE`, aborts and rolls back `Booking`. |
| **Prior Wallet Funds Spent While Waiting for Crypto** | `mark_payment_successful` locks `Wallet`, credits `net_amount`, sees `available_balance < locked_total_price`, skips `PACKAGE_LOCK`, leaves `net_amount` in `available_balance`, and notifies student (`package_fallback`). |
| **Teacher Edits Offer or Price During `NEEDS_REVIEW`** | Auto-Fulfill reads exclusively from `Order.locked_checkout_snapshot` if settled within `expires_at + ORDER_GRACE_HOURS` (48h). Late TXIDs beyond 48h skip Auto-Fulfill and credit `available_balance`. |
| **Stale `PENDING` Order Conflict at Checkout** | Initiating `PACKAGE_CHECKOUT` or `SINGLE_LESSON_TOPUP` auto-cancels an unclaimed, payment-less `PENDING` order; returns `409 Conflict` if an existing order has `claimed_at` or `PENDING_VERIFICATION`/`NEEDS_REVIEW` payment. |
| **Student Self-Cancels Heavily Used Package (`refund == $0.00`)** | Blocked at service (`ZeroRefundCancellationError`) and UI; student retains remaining credits until expiry. |
| **Repeated Post-Expiry Student Cancellation Loop** | `student_grace_used` permits at most one 7-day grace window per package for `STUDENT_CANCELLED`. Subsequent post-expiry student cancels never extend `grace_expires_at`. |
| **Booking Scheduled Way Past Expiry** | Blocked at `book_slot` by `start_at <= expires_at + 7d` (or `start_at <= grace_expires_at` during grace). |
| **Expiry Sweep While Bookings Are Open (`reserved_credits > 0`)** | Package transitions `ACTIVE -> EXPIRED` (blocking new bookings), while `forfeit_expired_packages_task` strictly skips `reserved_credits > 0` until all bookings/disputes settle. |
| **Account Anonymization (`deactivate_and_anonymize_user`)** | Blocked if `wallet.package_balance != 0` or any `StudentPackage` has `status in (ACTIVE, EXPIRED)` with `forfeited_at__isnull=True`. |

---

## 7. UX, Routes, Dashboard Integration & Legal Terms (`2026.2`)

### 7.1 Storefront & Checkout (`portfolio/home.html` & `packages/`)
- **Tabbed Storefront**: `50 mins` (default) / `25 mins` tabs on `home.html`. Trial CTA card sits prominently above the tabs (`offers_trial` & `is_trial_eligible`).
- **Cards**: Each tab shows `1 Lesson` (via Single-Lesson Checkout) + active `STANDARD` offers + active `PUBLIC` `CUSTOM` offers, anchored on **per-lesson price** (`$18.00 / lesson`), `% OFF` pill badge, and total price + validity underneath (`$90.00 total · Valid 90 days`).
- **Targeted Private Offers**: Logged-in students in `offer.eligible_students` see a highlighted **"Special Offer for You"** section above the tabs.
- **Unauthenticated Clicks**: Redirect to `accounts:login` with `?next=/?buy_offer=<id>` (or `?buy_single=<option>`) so students resume directly into checkout after signup/login.
- **Checkout Modal**:
  1. Checks `TermsAcceptance` (`2026.2`) first if unaccepted.
  2. Shows wallet deduction breakdown (`Package Total`, `Available Wallet Balance`, `Amount Due Now`).
  3. If `shortfall == 0`: 1-click **"Confirm & Buy with Wallet"**.
  4. If `0 < shortfall < DUST_THRESHOLD ($1.00)`: floor crypto `Order.amount` to `max(shortfall, DUST_THRESHOLD)` (`$1.00`, noting the tiny remainder stays in `available_balance`) alongside the `$20.00` quick-fill option.
  5. If `0 < shortfall < 10.00`: displays exchange withdrawal fee/minimum warning + 1-click **"Deposit $20.00 instead (buy + keep remainder in wallet)"** alongside the shortfall option.
  6. Opens Step 2 BEP-20 gate/QR/TXID flow (`_topup_modal.html` shared controller) and subscribes to `topup_status_updated` WS events for live transition to booking.
  7. Enforces `404 Not Found` on unauthorized `PRIVATE` / inactive offers and server-side trial eligibility validation on `SINGLE_LESSON_TOPUP(trial)`.

### 7.2 Student Booking, `My Packages`, `My Wallet` & Attribution
- **`Book a Lesson` (`booking/views.py`)**:
  - `Trial` (if eligible), `25-Minute Lesson`, `50-Minute Lesson` cards show active package credit availability (`"3 credits left · Expires Feb 12"`).
  - If >1 matching payment source exists (e.g., two active 50m packages or 1 package + sufficient `available_balance`), display a compact funding source selector pre-defaulted to FEFO.
- **`My Packages` (Student Sidebar)**:
  - Lists Active, Exhausted, Expired, and Cancelled packages with progress bars, expiry/grace countdowns, direct **"Book Lesson"** CTA, and **"Cancel Package"** button (opens live Clawback Preview modal; disabled with explanation if `reserved_credits > 0`, expired, in grace, or `refund == $0.00`).
- **`My Wallet` (`wallet/views.py`)**:
  - Summary row adds **Package Balance** alongside Available Balance, Reserved Funds, and Total Balance (`Total = Available + Reserved + Package`).
  - Transaction History adds a `Package` filter category chip surfacing all `PACKAGE_*` entries with student-safe descriptions.
- **Booking Cards, Detail Modal & Chat Anchors**:
  - Package-funded bookings display `"Package Credit · <package.title> ($<held_amount> value)"` on dashboard cards, `_lesson_detail_modal.html`, and `Booking Anchor` chat metadata.

### 7.3 Teacher `Packages`, `Finance`, `Student Management` & Celery Tasks
- **Teacher `Packages` Sidebar Tab**:
  - `Package Offers` tab: edit `STANDARD` offers (discount `0–90%`, validity, title, active toggle); create/edit/archive `CUSTOM` offers (duration, count, `DISCOUNT_PERCENT` / `FIXED_PRICE`, `PUBLIC` / `PRIVATE` student picker from all active students).
  - `Student Packages` tab: filterable list across all students showing remaining/reserved/used credits, `Extend Expiry` modal (mandatory reason -> `StudentPackageExpiryLog`), and read-only `Clawback Preview`.
- **Teacher `Finance` Fixes & Manual Top-Up Offer Support**:
  - Update `_build_finance_context` (`payments/views.py:411`) so `total_available = total_settled - total_reserved - total_package`, surface `total_package` in `_finance_overview.html`, and exclude `student_package__isnull=False` bookings from the cash `active_holds_total` metric.
  - Extend `ManualTopUpForm` with optional `target_offer` selector: auto-fills shortfall in UI, strictly requires **`amount > Decimal("0.00")`** even when `target_offer` is selected (preventing `$0.00` `CREDIT` entries from tripping `ledger_entry_amount_positive`), validates `wallet.available_balance + amount >= offer_total_price` (bypassing `$20` minimum when selected) plus `target_offer.is_active` / `PRIVATE` student eligibility, and invokes atomic Auto-Fulfill.
- **Teacher `Student Management` (`booking/views.py:673`)**:
  - Include students owning any `StudentPackage` alongside students with `CONFIRMED` or `COMPLETED` bookings.
- **New Celery Beat Tasks & Settings**:
  - Settings (`tutor_booking/settings.py`): `TERMS_CURRENT_VERSION = "2026.2"`, `PACKAGE_BOOKING_HORIZON_DAYS = 7`, `PACKAGE_POST_EXPIRY_GRACE_DAYS = 7`, `PACKAGE_EXPIRE_FORFEIT_DAYS = 30`, `PACKAGE_EXPIRY_WARNING_DAYS = 7`.
  - `packages.tasks.expire_packages_task` (hourly): transitions `ACTIVE -> EXPIRED` where `effective_expires_at <= now`.
  - `packages.tasks.package_expiry_warning_task` (daily): sends deduplicated 7-day warning email + in-app notification for `ACTIVE` packages with `available_credits > 0`.
  - `packages.tasks.forfeit_expired_packages_task` (daily): settles `EXPIRED` packages via `PACKAGE_EXPIRE_FORFEIT` when `forfeited_at__isnull=True`, `reserved_credits == 0`, and `now >= max(expires_at, grace_expires_at) + 30 days`.

### 7.4 Legal Terms Update (`2026.2`)
Update [terms-of-service.md](file:///f:/projects/tutor-booking/docs/legal/terms-of-service.md) to `Version: 2026.2`:
- Define **Package Balance** as non-withdrawable store credit committed to Lesson Packages (`Available` vs `Reserved` vs `Package` balances).
- Codify package **Expiration** (`expires_at`), the **Booking Horizon Cap** (`+7 days`), the **One-Shot Student / Teacher-Fault 7-Day Grace Period**, and **30-Day Post-Expiry Forfeit**.
- Codify **Mid-Package Cancellation & Discount Clawback** (requires 0 open bookings, unexpired active package, `refund > $0.00`, reprices used credits at regular single-lesson rate, releases remainder to `available_balance`).
- Codify `min_topup_amount` exemption for direct package and single-lesson checkouts.

---

## 8. Phased PR Breakdown & Verification Plan

### PR 1: Core Package Models, Wallet Extension, Ledger Migration & Reconciliation
- Create `packages` app (`PackageOffer`, `StudentPackage`, `StudentPackageExpiryLog`, constraints, data migration seeding 4 `STANDARD` offers per tenant + post-save signal for new tenants).
- Extend `Wallet` (`package_balance`, updated `CheckConstraint`), `LedgerEntry` (`package_after` with `db_default=Decimal("0.00")`, 6 new `EntryType`s), and `Booking.student_package`.
- Implement `wallet.services` package primitives, updated `compute_expected_balances` / `audit_wallet` / `reconcile_wallet_balances` / `repair_wallet_cache`, updated `_validate_deactivation_eligibility`, and `_build_finance_context` fix (`total_available` & cash holds isolation).
- Tests: PostgreSQL `trg_immutable_ledger_entry` zero-rewrite migration test, constraint violation tests (including `unique_student_package_per_source_order`), cross-table reconciliation tests.

### PR 2: Purchase, Hybrid `Order` Snapshot & Atomic Auto-Fulfill
- Extend `payments.Order` (`order_purpose`, `target_offer`, `target_lesson_option`, `locked_checkout_snapshot`), update `Order.clean()`, `create_topup_order()` stale-order superseding, and `_evaluate_matched_usdt_review_reason()` (`min_topup_amount` bypass for `PACKAGE_CHECKOUT` & `SINGLE_LESSON_TOPUP`).
- Implement `purchase_package_from_wallet()` and `fulfill_package_order()` inside `mark_payment_successful()` with unified WS/notification/email coordination (no balance flicker or spam), sub-`$1.00` shortfall flooring to `DUST_THRESHOLD`, `PRIVATE` offer `404` authorization, and `SINGLE_LESSON_TOPUP(trial)` eligibility checks.
- Extend `ManualTopUpForm` + `process_manual_topup()` with optional `target_offer` validation (`amount > Decimal("0.00")` and `available_balance + amount >= offer_total_price`). *(Keep `TERMS_CURRENT_VERSION` at `"2026.1"` in PR 2 so dark-launched production deployments do not gate existing users before the package UI launches in PR 4.)*
- Tests: multi-threaded PostgreSQL races (double-buy with same balance, retry double-mint protection on `source_order`, spent shortfall during crypto wait, stale `Order` replacement, mid-review offer price edit, sub-`$1.00` shortfall flooring, unauthorized `PRIVATE`/ineligible `trial` rejection, unified notification/WS assertions).

### PR 3: FEFO Booking, Lifecycle Settlement, Clawback & Celery Tasks
- Integrate FEFO & explicit source selection + horizon cap into `create_booking_with_hold()` under `TeacherProfile -> (Booking) -> Wallet -> StudentPackage`.
- Update `settle_booking()` and `waive_penalty()` (including independent `EXHAUSTED -> ACTIVE` and `EXPIRED -> ACTIVE` + grace reactivation) across all booking/dispute outcomes.
- Implement `cancel_student_package()` (with `$0.00` refund block), `extend_package_expiry()` (with boundary guards and `expiry_warning_sent_at` reset), and Celery Beat tasks (`expire_packages_task`, `package_expiry_warning_task`, `forfeit_expired_packages_task`).
- Tests: self-healing penny rounding fuzz suite (random book/cancel/complete permutations summing to exact `total_paid`), `book_slot` vs `cancel_package` concurrency test, infinite grace loop prevention tests, `waive_penalty` post-forfeit/cancel rejection tests.

### PR 4: Storefront, Checkout Modal, Student/Teacher Package UI & Terms `2026.2` Cutover
- Update [terms-of-service.md](file:///f:/projects/tutor-booking/docs/legal/terms-of-service.md) & `TERMS_CURRENT_VERSION` from `"2026.1"` to `"2026.2"` right alongside the public storefront cutover so existing students are prompted to accept package expiry and clawback terms only when packages go live.
- Update `portfolio/home.html` (`50 mins` / `25 mins` tabs, `1 Lesson` + Standard + Public Custom + Private Targeted Offers, logged-out `?buy_offer` redirect).
- Implement Package / Single-Lesson Checkout Modal (with `< $10` `$20.00` quick-fill, `TermsAcceptance` `2026.2` gate, live WebSocket transition).
- Update `student_booking.html`, `My Packages` student dashboard view, `student_wallet.html` (`Package Balance` card + `Package` ledger filter), Booking cards / `_lesson_detail_modal.html`, `student_management` roster, and Teacher `Packages` dashboard (`Offers` CRUD + `Student Packages` with `Extend Expiry` & `Clawback Preview`, plus `ManualTopUpForm` offer UI).
- Tests: Django view/permissions tests, `TermsAcceptance` `2026.2` cutover tests, and Jest frontend unit tests for checkout modal, booking source selector, and teacher package dashboard JS.
