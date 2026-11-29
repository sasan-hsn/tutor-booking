# PR 5A Runbook: Database Backup & Legacy Data Migration

**Ticket:** `#304` (`ops(payments): pr5a database backup and legacy data migration`)  
**Scope:** Execute a verified pre-migration production backup and isolated restore drill, apply PR 1–4 schema migrations plus `booking/0015_classify_legacy_external_bookings`, verify PostgreSQL financial invariants, and leave the system in pre-cutover state (`PaymentAddress.objects.count() == 0`, `Tenant.payments_enabled == False`) ready for PR 5B smoke testing.

All production commands assume execution from `/home/deployer/app` on the VPS.

---

## 1. Pre-Flight Checklist

1. **Confirm container health and clean working state:**
   ```bash
   cd /home/deployer/app
   docker compose -f docker-compose.prod.yml ps
   ```

2. **Execute pre-flight backup & isolated restore drill (no `--verify-pr5a`):**
   This dumps the live database (`scripts/backup.sh`), restores it into the isolated scratch database `tutor_booking_restore_test` (`scripts/restore.sh`), asserts table/row-count parity, runs `verify_database_integrity`, and drops the scratch database via cleanup `trap`.
   ```bash
   ./scripts/verify_backup_restore.sh --env prod --backup-dir /home/deployer/backups
   ```
   Record the verified database snapshot filename printed at the end (e.g. `/home/deployer/backups/backup_YYYYMMDD_HHMMSS_db.sql.gz`) before continuing.

3. **Stop application traffic and background workers during cutover:**
   ```bash
   docker compose -f docker-compose.prod.yml stop web celery_worker celery_beat
   ```

4. **Preview the migration plan (dry-run before applying):**
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py migrate --plan
   ```
   Confirm `booking.0015_classify_legacy_external_bookings` appears after `payments.0001_initial` and `booking.0014_booking_dispute_reason_alter_booking_status`.

---

## 2. Apply Migrations

Apply all pending migrations from PR 1 through PR 5A:

```bash
docker compose -f docker-compose.prod.yml run --rm web python manage.py migrate --noinput
```

What `booking/0015_classify_legacy_external_bookings` enforces:
- Asserts `PaymentAddress.objects.count() == 0` (aborts atomically if any receiving address was already provisioned prematurely).
- Updates all historical `Booking` rows with `payment_status="UNPAID"` to `payment_status="LEGACY_EXTERNAL"`, ensuring historical bookings never trigger wallet holds or ledger settlements.
- Preserves `$0.00` bookings in `payment_status="NOT_REQUIRED"`.

---

## 3. Post-Flight Verification Checklist

1. **Run PR 5A invariant verification:**
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py verify_pr5a_migration
   ```
   Verify output reports `PR 5A Verification Summary: PASSED (0 errors)` across all 6 checks:
   - `[1/6]` 0 unapplied migrations.
   - `[2/6]` PostgreSQL trigger `trg_immutable_ledger_entry` on `wallet_ledgerentry` is enabled and blocks both `UPDATE` and `DELETE` (verified via rolled-back probe transaction with zero leftover rows).
   - `[3/6]` All financial foreign keys across `Tenant`, `TermsAcceptance`, `TenantPaymentAccount`, `PaymentAddress`, `Order`, `Payment`, `Payout`, `Wallet`, and `LedgerEntry` enforce `on_delete=models.PROTECT`.
   - `[4/6]` `PaymentAddress` count is `0` (initial address provisioning deferred to PR 5B).
   - `[5/6]` `0` bookings remain in `payment_status="UNPAID"`.
   - `[6/6]` All `Tenant` rows remain `payments_enabled=False` (activation deferred to PR 5C).

2. **Run general database & media integrity check:**
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py verify_database_integrity
   ```

3. **Run post-flight backup & restore verification drill (with `--verify-pr5a`):**
   ```bash
   ./scripts/verify_backup_restore.sh --env prod --backup-dir /home/deployer/backups --verify-pr5a
   ```

4. **Preview rollback dry-run (verifies clean reverse plan without modifying DB):**
   ```bash
   docker compose -f docker-compose.prod.yml run --rm web python manage.py migrate booking 0014 --plan
   ```

5. **Restart services and verify health:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d
   docker compose -f docker-compose.prod.yml ps
   curl -I https://englishwithmary.ir/health/
   ```

---

## 4. Rollback Plan

### Option A: Reverse Data Migration Only (Zero Data Loss)
If you need to revert the legacy booking classification while keeping schema intact:

```bash
docker compose -f docker-compose.prod.yml stop web celery_worker celery_beat
docker compose -f docker-compose.prod.yml run --rm web python manage.py migrate booking 0014 --plan
docker compose -f docker-compose.prod.yml run --rm web python manage.py migrate booking 0014
```
`reverse_legacy_external_bookings` transitions `LEGACY_EXTERNAL` bookings back to `UNPAID` without modifying `NOT_REQUIRED` bookings or dropping any rows.

### Option B: Full Pre-Migration Snapshot Restore (Disaster Fallback)
If schema migrations must be completely reverted to the pre-PR 5A state:

```bash
docker compose -f docker-compose.prod.yml stop web celery_worker celery_beat

TARGET_DB_FILE="/home/deployer/backups/backup_YYYYMMDD_HHMMSS_db.sql.gz"
./scripts/restore.sh \
  --db-file "$TARGET_DB_FILE" \
  --env prod \
  --target-db tutor_booking_prod \
  --dangerously-restore-to-production

docker compose -f docker-compose.prod.yml run --rm web python manage.py verify_database_integrity
docker compose -f docker-compose.prod.yml up -d
```
