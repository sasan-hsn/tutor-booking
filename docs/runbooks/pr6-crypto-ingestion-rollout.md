# PR 6 Runbook: Automated BSC (BEP-20) USDT Ingestion Rollout, Shadow-Testing & Kill-Switch

**Ticket:** `#341` (`ops(payments): enable_crypto_ingestion command, rollout/kill-switch runbook and concurrency suite`)  
**Prerequisites:**
1. Phase 1 (`Tenant.payments_enabled = True`) and an `ACTIVE` `crypto_usdt` `PaymentAddress` are already live in production (`docs/runbooks/pr5c-production-activation.md`).
2. Two **independent**, non-rate-limited BNB Smart Chain (BSC) JSON-RPC 2.0 endpoints (`BSC_RPC_PRIMARY_URL` and `BSC_RPC_SECONDARY_URL`, plus optional `BSC_RPC_READ_FALLBACK_URL`) are provisioned.
3. Database backup verified (`scripts/verify_backup_restore.sh`).

All production commands assume execution from `/home/deployer/app` on the VPS using `docker compose -f docker-compose.prod.yml ...`.

---

## 1. Controlled Cutover & `$20.00` Mainnet Shadow-Test

### Step 1: Deploy Code & Additive Migrations with `AUTO_CREDIT_ENABLED=False`
1. Confirm `.env.prod` contains all PR 6 settings from `.env.prod.example` with **`AUTO_CREDIT_ENABLED=False`** (so every verified deposit enters `NEEDS_REVIEW` for manual inspection during shadow-testing) and distinct `BSC_RPC_PRIMARY_URL` / `BSC_RPC_SECONDARY_URL`.
2. Deploy containers and apply additive PR 6 migrations (`0003_blockchainscanstate_order_txid_attempt_count_and_more`, `0004_backfill_manual_payment_txhash`), which backfill Phase 1 manual `txhash` values and add the PostgreSQL partial unique constraints without locking writes:
   ```bash
   docker compose -f docker-compose.prod.yml pull || true
   docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml exec web python manage.py migrate
   ```
3. Verify existing Phase 1 health and `TenantPaymentAccount` state before activation (`ingestion_enabled` is still `False`):
   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py verify_database_integrity
   ```

### Step 2: Dry-Run & Live Dual-Node Activation (`enable_crypto_ingestion`)
1. Run `enable_crypto_ingestion` in **dry-run mode** (no `--confirm`). This validates `Tenant.payments_enabled=True`, an `ACTIVE` `crypto_usdt` `PaymentAddress`, distinct non-empty `BSC_RPC_PRIMARY_URL` and `BSC_RPC_SECONDARY_URL`, and executes live `eth_chainId == 56` and `safe_block` probes against **both** RPC nodes with zero database writes:
   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py enable_crypto_ingestion \
     --tenant-id=<TENANT_ID>
   ```
2. Once the dry-run reports `[DRY RUN] Prerequisites and dual-node BSC RPC probes verified`, run with `--confirm`:
   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py enable_crypto_ingestion \
     --tenant-id=<TENANT_ID> \
     --confirm
   ```
   Inside `transaction.atomic()`, this initializes `BlockchainScanState(provider="crypto_usdt")` at `max(0, safe_block - BSC_INITIAL_LOOKBACK_BLOCKS)` when `last_scanned_block == 0`, sets `TenantPaymentAccount(tenant=tenant, provider="crypto_usdt", ingestion_enabled=True)`, and preserves the initial `ingestion_enabled_at` timestamp in `config` on re-runs.

### Step 3: Execute `$20.00` Mainnet Shadow-Test (`AUTO_CREDIT_ENABLED=False`)
1. Using a test student account on the tenant, open **Top Up Balance**, create a **`$20.00` Top-Up Order**, send exactly **`20.00` BEP-20 USDT** on BSC mainnet to the tenant's `ACTIVE` receiving address, and submit the `0x...` TXID (or BscScan URL).
2. Confirm Celery worker / sweeper completes dual-node 2-of-2 verification and routes the payment to **`NEEDS_REVIEW`** (`review_reason="auto_credit_disabled"`, or `"first_deposit"` if it is the test student's initial crypto deposit; `raw_metadata["verified_at"]` populated, zero premature wallet credit).
3. Open **Teacher Dashboard -> Finance -> Crypto Deposit Review Queue** (`/dashboard/finance/`), confirm the `$20.00` deposit appears with a valid BscScan link and `Verified on-chain` badge, and click **Approve & Credit** (1-click approval).
4. Verify the student wallet settled balance increased by exactly `$20.00`, an immutable `LedgerEntry` was created with `"BEP-20 USDT deposit: 0x..."`, and `reconcile_wallet_balances_task` reports **zero drift**:
   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py reconcile_wallet_balances --tenant-id=<TENANT_ID>
   docker compose -f docker-compose.prod.yml exec web python manage.py shell -c \
     "from wallet.tasks import reconcile_wallet_balances_task; d = reconcile_wallet_balances_task(); print('Discrepancies:', d); assert d == 0"
   ```

### Step 4: Enable Live Auto-Crediting (`AUTO_CREDIT_ENABLED=True`)
1. Only after Step 3 completes cleanly with zero discrepancies, update `.env.prod`:
   ```dotenv
   AUTO_CREDIT_ENABLED=True
   ```
2. Recreate `web`, `celery_worker`, and `celery_beat` so all processes pick up the updated environment:
   ```bash
   docker compose -f docker-compose.prod.yml up -d web celery_worker celery_beat
   ```
3. Monitor Sentry (`BlockchainScanLag`, `bsc_scan_failures`, `TOPUP_SECURITY_ALERT`) and the **Crypto Deposit Review Queue** for 48 hours.

---

## 2. Emergency Kill-Switch & Disable Procedure

Use this procedure immediately if you observe RPC instability, unexpected verification behavior, or an operational incident requiring automated crypto ingestion or auto-crediting to stop.

### Option A: Pause Auto-Crediting Only (Keep On-Chain Verification & Sweeper Running)
Set `AUTO_CREDIT_ENABLED=False` in `.env.prod` and restart `web`, `celery_worker`, and `celery_beat`:
```bash
docker compose -f docker-compose.prod.yml up -d web celery_worker celery_beat
```
- **Effect:** New deposits still verify on-chain and capture into `NEEDS_REVIEW` (`auto_credit_disabled`), requiring explicit teacher **Approve & Credit** triage before any wallet balance is credited.

### Option B: Full Automated Ingestion Kill-Switch (`ingestion_enabled=False` + `AUTO_CREDIT_ENABLED=False`)
1. Set `AUTO_CREDIT_ENABLED=False` in `.env.prod` and restart `web`, `celery_worker`, and `celery_beat`.
2. Disable per-tenant ingestion on `TenantPaymentAccount`:
   ```bash
   docker compose -f docker-compose.prod.yml exec web python manage.py shell -c "
   from payments.models import TenantPaymentAccount
   updated = TenantPaymentAccount.objects.filter(
       tenant_id=<TENANT_ID>,
       provider='crypto_usdt',
   ).update(ingestion_enabled=False)
   print('Updated TenantPaymentAccount rows:', updated)
   "
   ```
3. **Confirm Kill-Switch Behavior:**
   - **Automated ingestion & auto-credit halt immediately:** `scan_finalized_blocks_task` skips disabled tenants (`get_monitored_addresses()` returns empty for disabled tenants), student TXID submission endpoints reject new TXID submissions, and the student Top-Up modal automatically falls back to the Phase 1 **Manual Deposit Claim** ("I Have Paid") flow.
   - **Open `NEEDS_REVIEW` items remain accessible:** The **Teacher Crypto Deposit Review Queue** on `/dashboard/finance/` remains rendered and all triage actions (**Approve & Credit**, **Assign Student & Credit**, **Manual USD Credit**, **Re-verify On-Chain**, **Manual Override & Credit**, and **Reject**) stay fully operational for any already-captured `NEEDS_REVIEW` payments.

### Re-Enabling After Incident Resolution
1. Verify root cause is resolved and run `reconcile_wallet_balances --tenant-id=<TENANT_ID>`.
2. Re-run `enable_crypto_ingestion --tenant-id=<TENANT_ID>` (dry-run) and `--confirm` (preserving the existing `BlockchainScanState` cursor and initial `ingestion_enabled_at` timestamp).
3. Restore `AUTO_CREDIT_ENABLED=True` only after confirming clean shadow-verification.
