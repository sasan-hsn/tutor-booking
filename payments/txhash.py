import re
from typing import Any, Optional
from urllib.parse import urlparse

from django.core.exceptions import ValidationError

_TXHASH_EMBEDDED_RE = re.compile(r"(?<![0-9a-fA-F])0[xX][0-9a-fA-F]{64}(?![0-9a-fA-F])")
_STRICT_TXHASH_RE = re.compile(r"^0x[0-9a-f]{64}$")
_WALLET_ADDRESS_RE = re.compile(r"^0x[0-9a-f]{40}$")
_BSCSCAN_HOSTS = frozenset({"bscscan.com", "www.bscscan.com"})

WALLET_ADDRESS_INSTEAD_OF_TXHASH_ERROR = (
    "That looks like a wallet address, not a transaction hash"
)
INVALID_TXHASH_ERROR = (
    "Enter a valid BSC transaction hash (0x followed by 64 hexadecimal characters) "
    "or a BscScan transaction URL."
)


def normalize_and_validate_txhash(raw_value: Optional[str]) -> str:
    """
    Normalize a user-submitted BSC transaction hash or BscScan transaction URL to
    lowercase '0x' + 64 hex characters, raising ValidationError with specific hints
    for 42-character wallet addresses or invalid inputs.
    """
    if not isinstance(raw_value, str):
        raise ValidationError(INVALID_TXHASH_ERROR)

    cleaned = raw_value.strip()
    if not cleaned:
        raise ValidationError(INVALID_TXHASH_ERROR)

    candidate = cleaned.lower()

    if "bscscan.com/" in candidate:
        url_to_parse = cleaned if "://" in cleaned else f"https://{cleaned.lstrip('/')}"
        parsed = urlparse(url_to_parse)
        host = (parsed.netloc or "").lower()
        if parsed.scheme.lower() not in {"http", "https"} or host not in _BSCSCAN_HOSTS:
            raise ValidationError(INVALID_TXHASH_ERROR)

        path_parts = [part for part in parsed.path.split("/") if part]
        if len(path_parts) == 2 and path_parts[0].lower() == "tx":
            candidate = path_parts[1].lower()
        elif (
            len(path_parts) == 2
            and path_parts[0].lower() == "address"
            and _WALLET_ADDRESS_RE.match(path_parts[1].lower())
        ):
            raise ValidationError(WALLET_ADDRESS_INSTEAD_OF_TXHASH_ERROR)
        else:
            raise ValidationError(INVALID_TXHASH_ERROR)

    if _WALLET_ADDRESS_RE.match(candidate):
        raise ValidationError(WALLET_ADDRESS_INSTEAD_OF_TXHASH_ERROR)

    if not _STRICT_TXHASH_RE.match(candidate):
        raise ValidationError(INVALID_TXHASH_ERROR)

    return candidate


def format_short_txhash(txhash: str) -> str:
    """Return a compact display form (first 10 chars + '...' + last 6 chars) for a 0x hash."""
    cleaned = txhash.strip().lower()
    return f"{cleaned[:10]}...{cleaned[-6:]}"


def extract_txhash_from_reference(raw_value: Optional[str]) -> Optional[str]:
    """
    Extract and normalize (lowercase '0x...') a 66-char transaction hash from a
    manual reference string or URL, or return None if no valid 0x+64-hex hash exists.
    """
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    match = _TXHASH_EMBEDDED_RE.search(cleaned)
    if match is None:
        return None
    return match.group(0).lower()


def extract_manual_payment_txhash(
    external_id: Optional[str],
    raw_metadata: Optional[Any],
) -> Optional[str]:
    """
    Resolve a normalized lowercase txhash from a manual Payment's raw_metadata
    reference_id or prefixed external_id (tenant_<id>:manual_<ref>).
    """
    if isinstance(raw_metadata, dict):
        from_meta = extract_txhash_from_reference(raw_metadata.get("reference_id"))
        if from_meta is not None:
            return from_meta

    if isinstance(external_id, str) and external_id:
        if ":manual_" in external_id:
            _, suffix = external_id.split(":manual_", 1)
            return extract_txhash_from_reference(suffix)
        return extract_txhash_from_reference(external_id)

    return None
