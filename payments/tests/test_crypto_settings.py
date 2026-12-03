import json
import os
import subprocess
import sys
from decimal import Decimal

from django.conf import settings
from django.test import SimpleTestCase

CRYPTO_SETTINGS_CASES = (
    ("AUTO_CREDIT_ENABLED", False, "true", True),
    (
        "BSC_RPC_PRIMARY_URL",
        "",
        "https://primary.bsc.example/",
        "https://primary.bsc.example/",
    ),
    (
        "BSC_RPC_SECONDARY_URL",
        "",
        "https://secondary.bsc.example/",
        "https://secondary.bsc.example/",
    ),
    (
        "BSC_RPC_READ_FALLBACK_URL",
        "",
        "https://fallback.bsc.example/",
        "https://fallback.bsc.example/",
    ),
    ("BSC_CHAIN_ID", 56, "97", 97),
    (
        "BSC_USDT_CONTRACT_ADDRESS",
        "0x55d398326f99059fF775485246999027B3197955",
        "0x1111111111111111111111111111111111111111",
        "0x1111111111111111111111111111111111111111",
    ),
    ("BSC_USDT_DECIMALS", 18, "6", 6),
    ("BSC_MIN_CONFIRMATIONS", 15, "20", 20),
    ("BSC_RPC_TIMEOUT_SECONDS", 8.0, "12.5", 12.5),
    ("BSC_SCAN_CHUNK_SIZE", 500, "250", 250),
    ("BSC_SCAN_MIN_CHUNK_SIZE", 10, "5", 5),
    ("BSC_SCAN_MAX_DURATION_SECONDS", 45, "30", 30),
    ("BSC_SCAN_LEASE_SECONDS", 90, "120", 120),
    ("BSC_INITIAL_LOOKBACK_BLOCKS", 200, "400", 400),
    ("BSC_SCAN_LAG_ALERT_MINUTES", 15, "25", 25),
    ("BSC_SCAN_FAILURE_ALERT_THRESHOLD", 5, "8", 8),
    ("DUST_THRESHOLD", Decimal("1.00"), "2.50", Decimal("2.50")),
    ("CEILING_THRESHOLD", Decimal("150.00"), "300.00", Decimal("300.00")),
    ("TXID_SUBMISSION_MAX_DAYS", 7, "14", 14),
    ("MAX_TXID_ATTEMPTS_PER_ORDER", 5, "3", 3),
    ("TXID_MISSING_FAIL_MINUTES", 10, "15", 15),
    ("TXID_RPC_OUTAGE_ESCALATION_MINUTES", 60, "90", 90),
    ("UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES", 10, "15", 15),
)


class CryptoSettingsTests(SimpleTestCase):
    def test_crypto_deposit_settings_defaults(self):
        for name, default_val, _, _ in CRYPTO_SETTINGS_CASES:
            with self.subTest(setting=name):
                actual = getattr(settings, name)
                if isinstance(default_val, bool):
                    self.assertIs(actual, default_val)
                else:
                    self.assertEqual(actual, default_val)
                    self.assertIs(type(actual), type(default_val))

    def test_crypto_deposit_settings_respect_env_overrides(self):
        env = os.environ.copy()
        env.setdefault(
            "DATABASE_URL",
            "postgresql://postgres:postgrespassword@127.0.0.1:6544/tutor_booking_test_db",
        )
        env.update(
            {name: raw_override for name, _, raw_override, _ in CRYPTO_SETTINGS_CASES}
        )

        names_json = json.dumps([name for name, _, _, _ in CRYPTO_SETTINGS_CASES])
        script = (
            "import json; "
            "from tutor_booking import settings as s; "
            f"names = {names_json}; "
            "print(json.dumps({n: str(getattr(s, n)) if hasattr(getattr(s, n), 'as_tuple') else getattr(s, n) for n in names}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc.stdout.strip())
        for name, _, _, expected_val in CRYPTO_SETTINGS_CASES:
            with self.subTest(setting=name):
                expected = (
                    str(expected_val)
                    if isinstance(expected_val, Decimal)
                    else expected_val
                )
                self.assertEqual(parsed[name], expected)
