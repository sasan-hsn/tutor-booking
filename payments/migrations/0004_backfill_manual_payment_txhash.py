import logging
import re

from django.db import migrations

logger = logging.getLogger(__name__)

_TXHASH_EMBEDDED_RE = re.compile(
    r"(?<![0-9a-fA-F])0[xX][0-9a-fA-F]{64}(?![0-9a-fA-F])"
)


def _extract_txhash_from_reference(raw_value):
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    match = _TXHASH_EMBEDDED_RE.search(cleaned)
    if match is None:
        return None
    return match.group(0).lower()


def _extract_manual_payment_txhash(external_id, raw_metadata):
    if isinstance(raw_metadata, dict):
        from_meta = _extract_txhash_from_reference(raw_metadata.get("reference_id"))
        if from_meta is not None:
            return from_meta

    if isinstance(external_id, str) and external_id:
        if ":manual_" in external_id:
            _, suffix = external_id.split(":manual_", 1)
            return _extract_txhash_from_reference(suffix)
        return _extract_txhash_from_reference(external_id)

    return None


def backfill_manual_payment_txhash(apps, schema_editor):
    Payment = apps.get_model("payments", "Payment")
    db_alias = schema_editor.connection.alias

    seen_active_txhashes = {
        tx.lower()
        for tx in Payment.objects.using(db_alias)
        .filter(
            provider="manual",
            txhash__isnull=False,
            log_index__isnull=True,
        )
        .exclude(status="FAILED")
        .values_list("txhash", flat=True)
        if tx
    }

    candidates = (
        Payment.objects.using(db_alias)
        .filter(provider="manual", txhash__isnull=True)
        .order_by("id")
    )
    for payment in candidates.iterator():
        extracted = _extract_manual_payment_txhash(
            payment.external_id, payment.raw_metadata
        )
        if extracted is None:
            continue

        enforces_active_uniqueness = (
            payment.log_index is None and payment.status != "FAILED"
        )
        if enforces_active_uniqueness and extracted in seen_active_txhashes:
            logger.warning(
                "Skipping manual payment txhash backfill for payment_id=%s "
                "due to active duplicate txhash=%s",
                payment.id,
                extracted,
            )
            continue

        if enforces_active_uniqueness:
            seen_active_txhashes.add(extracted)

        payment.txhash = extracted
        payment.save(update_fields=["txhash"])


def reverse_manual_payment_txhash(apps, schema_editor):
    Payment = apps.get_model("payments", "Payment")
    db_alias = schema_editor.connection.alias

    populated = (
        Payment.objects.using(db_alias)
        .filter(provider="manual", txhash__isnull=False)
        .order_by("id")
    )
    for payment in populated.iterator():
        extracted = _extract_manual_payment_txhash(
            payment.external_id, payment.raw_metadata
        )
        if extracted is not None and payment.txhash == extracted:
            payment.txhash = None
            payment.save(update_fields=["txhash"])


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0003_blockchainscanstate_order_txid_attempt_count_and_more"),
    ]

    operations = [
        migrations.RunPython(
            backfill_manual_payment_txhash,
            reverse_code=reverse_manual_payment_txhash,
        ),
    ]
