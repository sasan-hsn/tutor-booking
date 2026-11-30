import re
from typing import Any, Optional

_TXHASH_EMBEDDED_RE = re.compile(r"(?<![0-9a-fA-F])0[xX][0-9a-fA-F]{64}(?![0-9a-fA-F])")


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
