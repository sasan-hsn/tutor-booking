from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from payments.txhash import normalize_and_validate_txhash


class NormalizeAndValidateTxhashTests(SimpleTestCase):
    SAMPLE_HASH = "0x" + "a1b2c3d4" * 8
    MIXED_CASE_HASH = "0X" + "A1b2C3d4" * 8
    WALLET_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def test_accepts_raw_hash_with_whitespace_and_mixed_case(self):
        result = normalize_and_validate_txhash(f"  \t{self.MIXED_CASE_HASH}\n ")
        self.assertEqual(result, self.SAMPLE_HASH)

    def test_extracts_hash_from_bscscan_urls_ignoring_query_and_fragment(self):
        urls = [
            f"https://bscscan.com/tx/{self.MIXED_CASE_HASH}",
            f"https://www.bscscan.com/tx/{self.MIXED_CASE_HASH}/",
            f"http://bscscan.com/tx/{self.MIXED_CASE_HASH}?tab=logs#eventlog",
            f"  www.bscscan.com/tx/{self.MIXED_CASE_HASH}?foo=bar  ",
            f"bscscan.com/tx/{self.MIXED_CASE_HASH}#top",
        ]
        for raw_url in urls:
            with self.subTest(raw_url=raw_url):
                self.assertEqual(
                    normalize_and_validate_txhash(raw_url), self.SAMPLE_HASH
                )

    def test_rejects_wallet_address_with_specific_hint(self):
        for raw in (
            self.WALLET_ADDRESS,
            f"  {self.WALLET_ADDRESS.lower()}  ",
            f"https://bscscan.com/address/{self.WALLET_ADDRESS}",
            f"https://bscscan.com/tx/{self.WALLET_ADDRESS}",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError) as ctx:
                    normalize_and_validate_txhash(raw)
                self.assertIn(
                    "That looks like a wallet address, not a transaction hash",
                    str(ctx.exception),
                )

    def test_rejects_non_txid_inputs_and_malformed_hashes(self):
        invalid_inputs = [
            "",
            "   ",
            None,
            "0x1234",
            "a1b2c3d4" * 8,  # missing 0x prefix
            "0x" + "g" * 64,  # non-hex
            "0x" + "a" * 63,  # 63 hex chars
            "0x" + "a" * 65,  # 65 hex chars
            f"sent tx {self.SAMPLE_HASH} earlier",  # arbitrary surrounding prose
            f"https://etherscan.io/tx/{self.SAMPLE_HASH}",  # wrong explorer host
            f"https://bscscan.com/token/{self.SAMPLE_HASH}",  # wrong path
        ]
        for raw in invalid_inputs:
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError):
                    normalize_and_validate_txhash(raw)
