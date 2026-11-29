# PR 5C Runbook: Production Activation (`Tenant.payments_enabled = True`)

**Ticket:** `#306` (`ops(payments): pr5c production activation payments enabled`)  
**Label:** `owner-run` (executed by the repository owner)  
**Prerequisites:**
1. Ticket 12 (`#297`): `docs/legal/terms-of-service.md` drafted, reviewed, and aligned with `settings.TERMS_CURRENT_VERSION`.
2. Ticket 13 (`#298`): Student Terms acceptance gate modal deployed and enforced on student booking and top-up flows.
3. Ticket 18 (`#305` / PR 5B): Live micro-topup smoke test & full-cycle rehearsal completed (`verify_pr5b_rehearsal` and `reconcile_wallet_balances` passed with 0 errors).

All production commands assume execution from `/home/deployer/app` on the VPS.

---

## 1. Pre-Flight Dry-Run & Residual Booking Check

1. **Look up your Tenant ID:**
   ```bash
   docker compose -f docker-compose.prod.yml run --rm --no-deps web python manage.py shell -c \
     "from accounts.models import Tenant; print([(t.id, t.name, t.payments_enabled) for t in Tenant.objects.all()])"
   ```

2. **Run `enable_tenant_payments` in dry-run mode (without `--confirm`):**
   This verifies `docs/legal/terms-of-service.md` matches `settings.TERMS_CURRENT_VERSION`, confirms an `ACTIVE` `crypto_usdt` `PaymentAddress` exists, asserts zero wallet reconciliation drift, and counts any residual `UNPAID` bookings without modifying the database.
   ```bash
   docker compose -f docker-compose.prod.yml run --rm --no-deps web python manage.py enable_tenant_payments \
     --tenant-id=<TENANT_ID>
   ```

---

## 2. Production Activation Cutover

Execute the cutover command with `--confirm`:

```bash
docker compose -f docker-compose.prod.yml run --rm --no-deps web python manage.py enable_tenant_payments \
  --tenant-id=<TENANT_ID> \
  --confirm
```

Inside a single atomic transaction (`Tenant.objects.select_for_update()`), this command:
1. Re-validates all prerequisites (Terms document & version, `ACTIVE` `PaymentAddress`, and `reconcile_wallet_balances` == 0 discrepancies).
2. Migrates any residual `UNPAID` bookings on the tenant to `LEGACY_EXTERNAL` (preserving `NOT_REQUIRED`, `RESERVED`, `CONSUMED`, and `RELEASED` records).
3. Sets `Tenant.payments_enabled = True` (idempotent if re-run).

---

## 3. Post-Cutover Verification Checklist

1. **Run the read-only PR 5C verification script:**
   ```bash
   # VPS / Production:
   ./scripts/verify_pr5c_activation.sh --env prod --tenant-id <TENANT_ID>

   # Local / Windows Git Bash (with venv active):
   ./scripts/verify_pr5c_activation.sh --env local --tenant-id <TENANT_ID>
   ```
   Or invoke the Django commands directly:
   ```bash
   python manage.py verify_pr5c_activation --tenant-id=<TENANT_ID>
   python manage.py reconcile_wallet_balances --tenant-id=<TENANT_ID>
   ```

2. **Manual smoke checks in browser:**
   - [ ] Legal terms version (`settings.TERMS_CURRENT_VERSION`) is active and displayed to students before booking or top-up.
   - [ ] `Tenant.payments_enabled` is verified as `True`.
   - [ ] Attempting to book a paid lesson with `$0.00` available balance returns HTTP `402` (`Insufficient balance for booking hold`) and displays the insufficient-balance alert with the **Top Up Balance** (`/wallet/?topup=1`) deposit modal shortcut.
   - [ ] Attempting to create an `UNPAID` booking in Django (`Booking.objects.create(..., payment_status="UNPAID")`) raises `ValidationError`.
   - [ ] `verify_pr5c_activation` outputs **`PR 5C Activation Verification Summary: PASSED (0 errors)`**.

---

## 4. Emergency Rollback

If you must temporarily pause prepaid enforcement while investigating an operational incident:

```bash
docker compose -f docker-compose.prod.yml run --rm --no-deps web python manage.py shell -c \
  "from accounts.models import Tenant; t = Tenant.objects.get(pk=<TENANT_ID>); t.payments_enabled = False; t.save(update_fields=['payments_enabled'])"
```

> [!WARNING]
> Only disable `payments_enabled` during an emergency incident; any `UNPAID` bookings created while `payments_enabled=False` must be reclassified to `LEGACY_EXTERNAL` via `enable_tenant_payments --tenant-id=<TENANT_ID> --confirm` before re-enabling.
