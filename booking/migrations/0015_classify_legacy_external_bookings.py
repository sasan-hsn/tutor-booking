from django.db import migrations


def classify_legacy_external_bookings(apps, schema_editor):
    PaymentAddress = apps.get_model("payments", "PaymentAddress")
    address_count = PaymentAddress.objects.count()
    if address_count != 0:
        raise RuntimeError(
            f"PR 5A invariant violation: expected 0 PaymentAddress records before "
            f"legacy booking classification, found {address_count}."
        )

    Booking = apps.get_model("booking", "Booking")
    Booking.objects.filter(payment_status="UNPAID").update(
        payment_status="LEGACY_EXTERNAL"
    )


def reverse_legacy_external_bookings(apps, schema_editor):
    Booking = apps.get_model("booking", "Booking")
    Booking.objects.filter(payment_status="LEGACY_EXTERNAL").update(
        payment_status="UNPAID"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("booking", "0014_booking_dispute_reason_alter_booking_status"),
        ("payments", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            classify_legacy_external_bookings,
            reverse_code=reverse_legacy_external_bookings,
        ),
    ]
