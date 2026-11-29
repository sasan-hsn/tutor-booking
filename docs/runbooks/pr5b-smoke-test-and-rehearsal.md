# PR 5B Runbook: Live Micro-Topup Smoke Test & Full-Cycle Rehearsal

**Ticket:** `#305` (`ops(payments): pr5b live micro-topup smoke test and full-cycle rehearsal`)  
**Label:** `owner-run` (executed by the repository owner in coordination with the teacher)  
**Prerequisite:** PR 5A (`#304`) completed and verified (`python manage.py verify_pr5a_migration` passed with 0 errors).

---

## Important Pre-Rehearsal Notes

1. **Booking Hold Requirement (`payments_enabled = True`)**:
   `booking.services.create_booking_with_hold` only places a `RESERVED` wallet hold when `tenant.payments_enabled` is `True`.
   - **Recommended:** Execute the full rehearsal on **staging** with `payments_enabled = True`, **or** during a brief, controlled rehearsal window on production (after confirming with the teacher that no real student is booking during that window), then decide whether to keep `payments_enabled` off until PR 5C or proceed directly to PR 5C.
2. **Minimum Top-Up Amount (`$20.00` Default)**:
   Issue `#305` describes a `$10.00` micro-topup in Step 3, while the platform default `Tenant.min_topup_amount` (`settings.MIN_TOPUP_AMOUNT`) is **`$20.00`** (enforced by `_validate_topup_amount` on both `create_topup_order` and `process_manual_topup`).
   - **Deviation for Step 3:** To avoid mutating `Tenant.min_topup_amount` in production configuration, execute Step 3 with a **`$20.00` second top-up** followed by a **full `$20.00` refund** so the test student's balance cleanly returns to `$0.00`.

---

## 0. Pre-Flight Check

1. Confirm PR 5A invariants are intact (`PaymentAddress` count is `0`, `0` `UNPAID` bookings):
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py verify_pr5a_migration
   ```
2. Look up your Tenant ID and create/verify your dedicated test student account (e.g. `smoke-student@englishwithmary.ir`).
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py shell -c \
     "from accounts.models import Tenant; print([(t.id, t.name, t.payments_enabled) for t in Tenant.objects.all()])"
   ```

---

## 1. Initial Teacher Address Provisioning (First Address Rule)

Provision the teacher's real BEP-20 USDT deposit address (EIP-55 validated). Because the tenant starts with zero `PaymentAddress` rows, the **First Address Rule** activates it immediately (`status="ACTIVE"`, `activates_at=now()`, zero 24-hour cooldown):

- **Option A — Management Command:**
  ```bash
  docker compose -f docker-compose.prod.yml run --rm web python manage.py set_tenant_address \
    --tenant-id=<TENANT_ID> \
    --address=<0xYOUR_BEP20_ADDRESS>
  ```
- **Option B — Teacher Dashboard UI:**
  Log in as the teacher → **Finance** tab → **Receiving Address** → enter the BEP-20 address and current password → save.

**Verify:**
- [ ] Output/UI confirms status is **`ACTIVE`** immediately (zero cooldown).
- [ ] Address matches the exact EIP-55 checksummed BEP-20 address.

---

## 2. Step 1: Deposit & Crediting ($20.00 Micro-Topup)

1. Log in as the **test student** and accept the Terms & Conditions modal if prompted.
2. Open the **Top-Up** modal, confirm the **BEP-20 (BNB Smart Chain) only** acknowledgment checkbox, and generate a **`$20.00`** deposit order.
   - Verify the displayed address and QR code match the teacher's active BEP-20 address.
3. Click **"I Have Paid"** and submit a test transaction hash (e.g. `0xsmoke_step1_001` — or a real $20.00 BEP-20 micro-transfer txhash if testing live on-chain transfer).
4. Log in as the **teacher** → check notification / email alert → open **Finance → Review Queue**.
5. Click **"Credit Deposit"** on the student's claim, verify the manual top-up modal is pre-filled (`student`, `$20.00`, `reference_id`), and submit.

**Verify:**
- [ ] Teacher received claim notification and saw the claim in Review Queue.
- [ ] Clicking "Credit Deposit" pre-filled the manual top-up form cleanly.
- [ ] Student wallet shows **`$20.00` available**, **`$0.00` reserved**, and the **navbar balance badge** updates to **`$20.00`**.

---

## 3. Step 2: Lesson Hold & Settlement

1. Ensure `Tenant.payments_enabled` is `True` for the rehearsal environment/window:
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py shell -c \
     "from accounts.models import Tenant; t = Tenant.objects.get(pk=<TENANT_ID>); t.payments_enabled = True; t.save(update_fields=['payments_enabled'])"
   ```
2. Ensure a test lesson slot priced at `$20.00` is available, then book it as the **test student**.
   - Verify wallet transitions: **available `$0.00`**, **reserved `$20.00`**, booking `payment_status="RESERVED"`.
3. As the **teacher**, accept the lesson request (`CONFIRMED`), wait for/advance the test lesson end time, and mark the lesson **`COMPLETED`**.

**Verify:**
- [ ] Booking hold placed: available `$20.00` → `$0.00`, reserved `$0.00` → `$20.00`.
- [ ] Completion settled hold (`CONSUMED`): reserved `$20.00` → `$0.00`, settled `$20.00` → `$0.00`.
- [ ] Dispute option is closed on the completed lesson.

---

## 4. Step 3: Refund Cycle ($20.00 Top-Up → Two-Stage Payout → $0.00)

*(Uses `$20.00` instead of `$10.00` to respect the default `$20.00` `min_topup_amount` without altering production tenant settings.)*

1. Repeat Step 1 for a second **`$20.00`** top-up + **"I Have Paid"** claim + teacher manual credit (student wallet available becomes **`$20.00`**).
2. As the **test student**, open **Request Refund**, enter a destination address and **`$20.00`**, and submit (`PENDING_CONFIRMATION`).
3. Open the confirmation email sent to the student and click the **24-hour verification link** to confirm (`REQUESTED`, `PAYOUT_HOLD` placed: available `$0.00`, reserved `$20.00`).
4. As the **teacher**, open **Finance → Payout Review Queue**:
   - Click **Mark Processing** (`PROCESSING`).
   - Click **Complete Payout** and enter a mock (or live) txhash (`0xsmoke_refund_001`) → `COMPLETED`.

**Verify:**
- [ ] Two-stage refund email confirmation token verified and transitioned payout to `REQUESTED`.
- [ ] Teacher transitioned payout `REQUESTED` → `PROCESSING` → `COMPLETED`.
- [ ] Student wallet balance returned cleanly to **`$0.00` available**, **`$0.00` reserved**, **`$0.00` settled**.

---

## 5. Mathematical Audit & Read-Only Verification

Run the strictly read-only verification helper and reconciliation command (on VPS or local Git Bash):

```bash
# VPS / Production:
./scripts/verify_pr5b_rehearsal.sh --env prod --tenant-id <TENANT_ID> --student-email <STUDENT_EMAIL>

# Local / Windows Git Bash (with venv active):
./scripts/verify_pr5b_rehearsal.sh --env local --tenant-id <TENANT_ID> --student-email <STUDENT_EMAIL>
```

Or run the Django management commands directly:
```bash
python manage.py verify_pr5b_rehearsal --tenant-id=<TENANT_ID> --student-email=<STUDENT_EMAIL>
python manage.py reconcile_wallet_balances --tenant-id=<TENANT_ID>
```

**Verify:**
- [ ] `verify_pr5b_rehearsal` outputs **`PR 5B Rehearsal Verification Summary: PASSED (0 errors)`**.
- [ ] `reconcile_wallet_balances` outputs **`Wallet Reconciliation PASSED: 0 discrepancies`**.

> [!IMPORTANT]
> If executing on production ahead of PR 5C (`#306`) and you temporarily enabled `Tenant.payments_enabled = True` for Step 2, restore `payments_enabled = False` until PR 5C's legal/terms gate and final cutover are completed.
