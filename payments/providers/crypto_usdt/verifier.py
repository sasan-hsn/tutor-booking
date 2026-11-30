import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Iterable, Optional

from django.conf import settings

from payments.eip55 import to_eip55_address
from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscChainIdMismatchError,
    BscRpcClient,
    BscRpcError,
    normalize_evm_address,
    parse_hex_int,
)

_TXHASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_BYTES32_HEX_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_ZERO_TOPIC_PREFIX = "0" * 24


class ReceiptOutcome(str, Enum):
    MATCHED_USDT = "MATCHED_USDT"
    MULTIPLE_USDT_LOGS = "MULTIPLE_USDT_LOGS"
    REVERTED = "REVERTED"
    WRONG_TOKEN = "WRONG_TOKEN"
    NATIVE_BNB = "NATIVE_BNB"
    WRONG_RECIPIENT = "WRONG_RECIPIENT"
    UNFINALIZED = "UNFINALIZED"
    NOT_FOUND = "NOT_FOUND"
    NODE_DIVERGENCE = "NODE_DIVERGENCE"
    RPC_UNAVAILABLE = "RPC_UNAVAILABLE"


@dataclass(frozen=True)
class DecodedTransfer:
    log_index: int
    contract_address: str
    from_address: str
    to_address: str
    raw_amount: str
    amount_usd: Optional[Decimal]
    raw_metadata: dict[str, Any]


@dataclass(frozen=True)
class NativeBnbTransfer:
    from_address: str
    to_address: str
    value_wei: str


@dataclass(frozen=True)
class ReceiptVerificationResult:
    outcome: ReceiptOutcome
    txhash: str
    block_number: Optional[int] = None
    block_hash: Optional[str] = None
    block_time: Optional[datetime] = None
    safe_block: Optional[int] = None
    status: Optional[int] = None
    transfers: tuple[DecodedTransfer, ...] = ()
    non_usdt_transfers: tuple[DecodedTransfer, ...] = ()
    native_bnb_transfer: Optional[NativeBnbTransfer] = None
    error_detail: str = ""


def quantize_usdt_amount(raw_uint256: int, decimals: int) -> Decimal:
    """Truncate a raw uint256 token amount downward (ROUND_DOWN) to USD cents."""
    if raw_uint256 < 0:
        raise ValueError("raw_uint256 must be non-negative.")
    if decimals < 0:
        raise ValueError("decimals must be non-negative.")
    cents = (raw_uint256 * 100) // (10**decimals)
    return Decimal(f"{cents // 100}.{cents % 100:02d}")


def _canonicalize_logs(
    logs: Any,
) -> Optional[list[tuple[int, str, tuple[str, ...], str, bool]]]:
    if not isinstance(logs, list):
        return None
    canonical: list[tuple[int, str, tuple[str, ...], str, bool]] = []
    for log in logs:
        if not isinstance(log, dict):
            return None
        try:
            log_index = parse_hex_int(log.get("logIndex"), field_name="logIndex")
            address = normalize_evm_address(log.get("address", ""))
        except (BscRpcError, ValueError):
            return None
        raw_topics = log.get("topics")
        if not isinstance(raw_topics, list) or not all(
            isinstance(t, str) for t in raw_topics
        ):
            return None
        topics = tuple(t.strip().lower() for t in raw_topics)
        raw_data = log.get("data")
        if not isinstance(raw_data, str):
            return None
        data = raw_data.strip().lower()
        removed = log.get("removed") is True
        canonical.append((log_index, address, topics, data, removed))
    canonical.sort()
    return canonical


def _decode_transfer_log(
    canonical_log: tuple[int, str, tuple[str, ...], str, bool],
) -> Optional[tuple[int, str, str, str, int]]:
    log_index, contract_addr, topics, data, removed = canonical_log
    if removed:
        return None
    if len(topics) != 3 or topics[0] != TRANSFER_TOPIC0:
        return None
    if not _BYTES32_HEX_RE.match(topics[1]) or not _BYTES32_HEX_RE.match(topics[2]):
        return None
    if topics[1][2:26] != _ZERO_TOPIC_PREFIX or topics[2][2:26] != _ZERO_TOPIC_PREFIX:
        return None
    if not _BYTES32_HEX_RE.match(data):
        return None

    from_addr = to_eip55_address(topics[1][26:])
    to_addr = to_eip55_address(topics[2][26:])
    raw_uint256 = int(data, 16)
    return (log_index, contract_addr, from_addr, to_addr, raw_uint256)


class BscTransferVerifier:
    """Dual-node 2-of-2 BSC receipt verifier and BEP-20 USDT transfer classifier."""

    def __init__(
        self,
        *,
        client: Optional[BscRpcClient] = None,
        usdt_contract_address: Optional[str] = None,
        usdt_decimals: Optional[int] = None,
    ) -> None:
        self._client = client if client is not None else BscRpcClient()
        self._usdt_contract_address = usdt_contract_address
        self._usdt_decimals = usdt_decimals

    @property
    def usdt_contract_address(self) -> str:
        raw = (
            settings.BSC_USDT_CONTRACT_ADDRESS
            if self._usdt_contract_address is None
            else self._usdt_contract_address
        )
        normalized = normalize_evm_address(raw)
        return to_eip55_address(normalized[2:])

    @property
    def usdt_decimals(self) -> int:
        return int(
            settings.BSC_USDT_DECIMALS
            if self._usdt_decimals is None
            else self._usdt_decimals
        )

    def verify_transaction(
        self,
        *,
        txhash: str,
        recipient_addresses: Iterable[str],
    ) -> ReceiptVerificationResult:
        cleaned_txhash = (
            (txhash or "").strip().lower() if isinstance(txhash, str) else ""
        )
        if not _TXHASH_RE.match(cleaned_txhash):
            raise ValueError(f"Invalid transaction hash: {txhash!r}")

        normalized_recipients = {
            normalize_evm_address(addr) for addr in recipient_addresses
        }

        primary_url = self._client.primary_url
        secondary_url = self._client.secondary_url
        if not primary_url or not secondary_url:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                error_detail="Both Primary and Secondary BSC RPC URLs are required.",
            )

        try:
            primary_health = self._client.probe_node(primary_url)
            secondary_health = self._client.probe_node(secondary_url)
            primary_receipt = self._client.get_transaction_receipt(
                primary_url, cleaned_txhash
            )
            secondary_receipt = self._client.get_transaction_receipt(
                secondary_url, cleaned_txhash
            )
        except BscChainIdMismatchError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                error_detail=f"chain_id_mismatch: {exc}",
            )
        except BscRpcError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                error_detail=str(exc),
            )

        agreed_safe_block = min(primary_health.safe_block, secondary_health.safe_block)

        if primary_receipt is None and secondary_receipt is None:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NOT_FOUND,
                txhash=cleaned_txhash,
                safe_block=agreed_safe_block,
            )

        if primary_receipt is None or secondary_receipt is None:
            found_receipt = (
                primary_receipt if primary_receipt is not None else secondary_receipt
            )
            missing_node_safe_block = (
                secondary_health.safe_block
                if primary_receipt is not None
                else primary_health.safe_block
            )
            assert found_receipt is not None
            try:
                found_block_num = parse_hex_int(
                    found_receipt.get("blockNumber"), field_name="found.blockNumber"
                )
            except BscRpcError as exc:
                return ReceiptVerificationResult(
                    outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                    txhash=cleaned_txhash,
                    safe_block=agreed_safe_block,
                    error_detail=str(exc),
                )
            if (
                found_block_num > missing_node_safe_block
                or found_block_num > agreed_safe_block
            ):
                return ReceiptVerificationResult(
                    outcome=ReceiptOutcome.UNFINALIZED,
                    txhash=cleaned_txhash,
                    block_number=found_block_num,
                    safe_block=agreed_safe_block,
                )
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                block_number=found_block_num,
                safe_block=agreed_safe_block,
                error_detail="One RPC node returned a finalized-height receipt while the other returned null.",
            )

        try:
            p_block_num = parse_hex_int(
                primary_receipt.get("blockNumber"), field_name="primary.blockNumber"
            )
            s_block_num = parse_hex_int(
                secondary_receipt.get("blockNumber"), field_name="secondary.blockNumber"
            )
            p_status = parse_hex_int(
                primary_receipt.get("status"), field_name="primary.status"
            )
            s_status = parse_hex_int(
                secondary_receipt.get("status"), field_name="secondary.status"
            )
        except BscRpcError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                safe_block=agreed_safe_block,
                error_detail=str(exc),
            )

        p_block_hash = str(primary_receipt.get("blockHash") or "").strip().lower()
        s_block_hash = str(secondary_receipt.get("blockHash") or "").strip().lower()
        p_logs = _canonicalize_logs(primary_receipt.get("logs"))
        s_logs = _canonicalize_logs(secondary_receipt.get("logs"))
        if p_logs is None or s_logs is None:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                safe_block=agreed_safe_block,
                error_detail="Malformed logs array in transaction receipt.",
            )

        if (
            p_block_num != s_block_num
            or p_block_hash != s_block_hash
            or not _BYTES32_HEX_RE.match(p_block_hash)
            or p_status != s_status
            or p_logs != s_logs
        ):
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                safe_block=agreed_safe_block,
                error_detail="Primary and Secondary receipts diverged.",
            )

        if p_block_num > agreed_safe_block:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.UNFINALIZED,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                safe_block=agreed_safe_block,
                status=p_status,
            )

        try:
            primary_block = self._client.get_block_by_number(primary_url, p_block_num)
            secondary_block = self._client.get_block_by_number(
                secondary_url, p_block_num
            )
        except BscRpcError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail=str(exc),
            )

        if primary_block is None or secondary_block is None:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail="Agreed finalized block missing when fetching timestamp.",
            )

        p_bhash = str(primary_block.get("hash") or "").strip().lower()
        s_bhash = str(secondary_block.get("hash") or "").strip().lower()
        try:
            p_ts = parse_hex_int(
                primary_block.get("timestamp"), field_name="primary.timestamp"
            )
            s_ts = parse_hex_int(
                secondary_block.get("timestamp"), field_name="secondary.timestamp"
            )
        except BscRpcError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail=str(exc),
            )

        if p_bhash != p_block_hash or s_bhash != p_block_hash or p_ts != s_ts:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail="Block hash or timestamp mismatch across nodes.",
            )

        block_time = datetime.fromtimestamp(p_ts, tz=timezone.utc)
        if p_status == 0:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.REVERTED,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
            )

        canonical_contract = self.usdt_contract_address
        normalized_usdt_contract = canonical_contract.lower()
        decimals = self.usdt_decimals

        matched_usdt: list[DecodedTransfer] = []
        non_usdt: list[DecodedTransfer] = []
        for clog in p_logs:
            decoded = _decode_transfer_log(clog)
            if decoded is None:
                continue
            log_index, contract_addr, from_addr, to_addr, raw_uint256 = decoded
            if to_addr.lower() not in normalized_recipients:
                continue
            raw_amount_str = str(raw_uint256)
            if contract_addr == normalized_usdt_contract:
                amount_usd = quantize_usdt_amount(raw_uint256, decimals)
                matched_usdt.append(
                    DecodedTransfer(
                        log_index=log_index,
                        contract_address=canonical_contract,
                        from_address=from_addr,
                        to_address=to_addr,
                        raw_amount=raw_amount_str,
                        amount_usd=amount_usd,
                        raw_metadata={
                            "raw_amount": raw_amount_str,
                            "token_decimals": decimals,
                            "token_symbol": "USDT",
                            "token_contract": canonical_contract,
                            "peg_assumption": "1_USDT_EQ_1_USD",
                        },
                    )
                )
            else:
                non_usdt.append(
                    DecodedTransfer(
                        log_index=log_index,
                        contract_address=contract_addr,
                        from_address=from_addr,
                        to_address=to_addr,
                        raw_amount=raw_amount_str,
                        amount_usd=None,
                        raw_metadata={
                            "raw_amount": raw_amount_str,
                            "token_contract": contract_addr,
                        },
                    )
                )

        if len(matched_usdt) == 1:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.MATCHED_USDT,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                transfers=tuple(matched_usdt),
            )

        if len(matched_usdt) > 1:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.MULTIPLE_USDT_LOGS,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                transfers=tuple(matched_usdt),
            )

        if non_usdt:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.WRONG_TOKEN,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                non_usdt_transfers=tuple(non_usdt),
            )

        try:
            primary_tx = self._client.get_transaction(primary_url, cleaned_txhash)
            secondary_tx = self._client.get_transaction(secondary_url, cleaned_txhash)
        except BscRpcError as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail=str(exc),
            )

        if primary_tx is None or secondary_tx is None:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail="Transaction missing from eth_getTransactionByHash on one or both nodes.",
            )

        p_to_raw = primary_tx.get("to")
        s_to_raw = secondary_tx.get("to")
        try:
            p_to = normalize_evm_address(p_to_raw) if p_to_raw is not None else None
            s_to = normalize_evm_address(s_to_raw) if s_to_raw is not None else None
            p_val = parse_hex_int(
                primary_tx.get("value"), field_name="primary.tx.value"
            )
            s_val = parse_hex_int(
                secondary_tx.get("value"), field_name="secondary.tx.value"
            )
        except (BscRpcError, ValueError) as exc:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail=str(exc),
            )

        if p_to != s_to or p_val != s_val:
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NODE_DIVERGENCE,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                error_detail="Transaction recipient or value diverged across nodes.",
            )

        if p_to is not None and p_to in normalized_recipients and p_val > 0:
            p_from_raw = primary_tx.get("from") or ""
            try:
                p_from_norm = normalize_evm_address(p_from_raw)
                from_eip55 = to_eip55_address(p_from_norm[2:])
            except ValueError:
                from_eip55 = str(p_from_raw)
            return ReceiptVerificationResult(
                outcome=ReceiptOutcome.NATIVE_BNB,
                txhash=cleaned_txhash,
                block_number=p_block_num,
                block_hash=p_block_hash,
                block_time=block_time,
                safe_block=agreed_safe_block,
                status=p_status,
                native_bnb_transfer=NativeBnbTransfer(
                    from_address=from_eip55,
                    to_address=to_eip55_address(p_to[2:]),
                    value_wei=str(p_val),
                ),
            )

        return ReceiptVerificationResult(
            outcome=ReceiptOutcome.WRONG_RECIPIENT,
            txhash=cleaned_txhash,
            block_number=p_block_num,
            block_hash=p_block_hash,
            block_time=block_time,
            safe_block=agreed_safe_block,
            status=p_status,
        )
