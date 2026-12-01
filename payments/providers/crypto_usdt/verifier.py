import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Iterable, Optional, Union

from django.conf import settings

from payments.eip55 import to_eip55_address
from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscChainIdMismatchError,
    BscRpcClient,
    BscRpcError,
    BscRpcProtocolError,
    normalize_evm_address,
    parse_hex_int,
)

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


@dataclass(frozen=True, order=True)
class _CanonicalLog:
    log_index: int
    address: str
    topics: tuple[str, ...]
    data: str
    removed: bool


@dataclass(frozen=True)
class _ParsedReceipt:
    block_number: int
    block_hash: str
    status: int
    logs: list[_CanonicalLog]


@dataclass(frozen=True)
class _DecodedTransferFields:
    log_index: int
    contract_address: str
    from_address: str
    to_address: str
    raw_uint256: int


@dataclass
class _VerificationContext:
    txhash: str
    safe_block: Optional[int] = None
    block_number: Optional[int] = None
    block_hash: Optional[str] = None
    block_time: Optional[datetime] = None
    status: Optional[int] = None

    def build_result(
        self,
        outcome: ReceiptOutcome,
        *,
        transfers: tuple[DecodedTransfer, ...] = (),
        non_usdt_transfers: tuple[DecodedTransfer, ...] = (),
        native_bnb_transfer: Optional[NativeBnbTransfer] = None,
        error_detail: str = "",
    ) -> ReceiptVerificationResult:
        return ReceiptVerificationResult(
            outcome=outcome,
            txhash=self.txhash,
            block_number=self.block_number,
            block_hash=self.block_hash,
            block_time=self.block_time,
            safe_block=self.safe_block,
            status=self.status,
            transfers=transfers,
            non_usdt_transfers=non_usdt_transfers,
            native_bnb_transfer=native_bnb_transfer,
            error_detail=error_detail,
        )


def quantize_usdt_amount(raw_uint256: int, decimals: int) -> Decimal:
    """Truncate a raw uint256 token amount downward (ROUND_DOWN) to USD cents."""
    if raw_uint256 < 0:
        raise ValueError("raw_uint256 must be non-negative.")
    if decimals < 0:
        raise ValueError("decimals must be non-negative.")
    # Exact integer arithmetic avoids precision loss on >28-digit uint256 values.
    cents = (raw_uint256 * 100) // (10**decimals)
    return Decimal(f"{cents // 100}.{cents % 100:02d}")


def parse_removed_flag(raw_removed: Any) -> bool:
    """Parse JSON-RPC `removed` log field (boolean or case-insensitive string)."""
    if isinstance(raw_removed, str):
        return raw_removed.strip().lower() == "true"
    return bool(raw_removed)


def _canonicalize_logs(logs: Any) -> list[_CanonicalLog]:
    if not isinstance(logs, list):
        raise BscRpcProtocolError("Receipt logs must be a list.")

    canonical: list[_CanonicalLog] = []
    for log in logs:
        if not isinstance(log, dict):
            raise BscRpcProtocolError("Receipt log entry must be a dict.")
        try:
            log_index = parse_hex_int(log.get("logIndex"), field_name="logIndex")
            address = normalize_evm_address(log.get("address", ""))
        except ValueError as exc:
            raise BscRpcProtocolError(f"Invalid log address: {exc}") from exc

        raw_topics = log.get("topics")
        if not isinstance(raw_topics, list) or not all(
            isinstance(topic, str) for topic in raw_topics
        ):
            raise BscRpcProtocolError("Receipt log topics must be a list of strings.")
        raw_data = log.get("data")
        if not isinstance(raw_data, str):
            raise BscRpcProtocolError("Receipt log data must be a string.")

        canonical.append(
            _CanonicalLog(
                log_index=log_index,
                address=address,
                topics=tuple(topic.strip().lower() for topic in raw_topics),
                data=raw_data.strip().lower(),
                removed=parse_removed_flag(log.get("removed")),
            )
        )
    canonical.sort()
    return canonical


def _parse_receipt(receipt: dict[str, Any], label: str) -> _ParsedReceipt:
    block_number = parse_hex_int(
        receipt.get("blockNumber"), field_name=f"{label}.blockNumber"
    )
    status = parse_hex_int(receipt.get("status"), field_name=f"{label}.status")
    raw_block_hash = receipt.get("blockHash")
    if not isinstance(raw_block_hash, str) or not _BYTES32_HEX_RE.match(
        raw_block_hash.strip()
    ):
        raise BscRpcProtocolError(f"Malformed {label}.blockHash: {raw_block_hash!r}.")
    logs = _canonicalize_logs(receipt.get("logs"))
    return _ParsedReceipt(
        block_number=block_number,
        block_hash=raw_block_hash.strip().lower(),
        status=status,
        logs=logs,
    )


def _decode_transfer_log(
    canonical_log: _CanonicalLog,
) -> Optional[_DecodedTransferFields]:
    if canonical_log.removed:
        return None
    topics = canonical_log.topics
    if len(topics) != 3 or topics[0] != TRANSFER_TOPIC0:
        return None
    if not _BYTES32_HEX_RE.match(topics[1]) or not _BYTES32_HEX_RE.match(topics[2]):
        return None
    if topics[1][2:26] != _ZERO_TOPIC_PREFIX or topics[2][2:26] != _ZERO_TOPIC_PREFIX:
        return None
    if not _BYTES32_HEX_RE.match(canonical_log.data):
        return None

    return _DecodedTransferFields(
        log_index=canonical_log.log_index,
        contract_address=canonical_log.address,
        from_address=to_eip55_address(topics[1][26:]),
        to_address=to_eip55_address(topics[2][26:]),
        raw_uint256=int(canonical_log.data, 16),
    )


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
    def client(self) -> BscRpcClient:
        """Return the underlying BSC JSON-RPC client used by this verifier."""
        return self._client

    @property
    def usdt_contract_address(self) -> str:
        raw = (
            settings.BSC_USDT_CONTRACT_ADDRESS
            if self._usdt_contract_address is None
            else self._usdt_contract_address
        )
        return to_eip55_address(normalize_evm_address(raw))

    @property
    def usdt_decimals(self) -> int:
        return int(
            settings.BSC_USDT_DECIMALS
            if self._usdt_decimals is None
            else self._usdt_decimals
        )

    def _unavailable_result(
        self, ctx: _VerificationContext, exc: Exception
    ) -> ReceiptVerificationResult:
        if isinstance(exc, BscChainIdMismatchError):
            detail = f"chain_id_mismatch: {exc}"
        else:
            detail = str(exc)
        return ctx.build_result(ReceiptOutcome.RPC_UNAVAILABLE, error_detail=detail)

    def _fetch_agreed_block_time(
        self,
        ctx: _VerificationContext,
        primary_url: str,
        secondary_url: str,
    ) -> Union[datetime, ReceiptVerificationResult]:
        assert ctx.block_number is not None
        try:
            primary_block = self._client.get_block_by_number(
                primary_url, ctx.block_number
            )
            secondary_block = self._client.get_block_by_number(
                secondary_url, ctx.block_number
            )
        except BscRpcError as exc:
            return self._unavailable_result(ctx, exc)

        if primary_block is None or secondary_block is None:
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="Agreed finalized block missing when fetching timestamp.",
            )

        primary_hash = str(primary_block.get("hash") or "").strip().lower()
        secondary_hash = str(secondary_block.get("hash") or "").strip().lower()
        try:
            primary_ts = parse_hex_int(
                primary_block.get("timestamp"), field_name="primary.timestamp"
            )
            secondary_ts = parse_hex_int(
                secondary_block.get("timestamp"), field_name="secondary.timestamp"
            )
        except BscRpcError as exc:
            return self._unavailable_result(ctx, exc)

        if (
            primary_hash != ctx.block_hash
            or secondary_hash != ctx.block_hash
            or primary_ts != secondary_ts
        ):
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="Block hash or timestamp mismatch across nodes.",
            )

        return datetime.fromtimestamp(primary_ts, tz=timezone.utc)

    def _classify_transfers(
        self,
        canonical_logs: list[_CanonicalLog],
        normalized_recipients: set[str],
    ) -> tuple[list[DecodedTransfer], list[DecodedTransfer]]:
        canonical_contract = self.usdt_contract_address
        normalized_usdt_contract = canonical_contract.lower()
        decimals = self.usdt_decimals

        matched_usdt: list[DecodedTransfer] = []
        non_usdt: list[DecodedTransfer] = []
        for canonical_log in canonical_logs:
            decoded = _decode_transfer_log(canonical_log)
            if decoded is None:
                continue
            if decoded.to_address.lower() not in normalized_recipients:
                continue

            raw_amount_str = str(decoded.raw_uint256)
            if decoded.contract_address == normalized_usdt_contract:
                matched_usdt.append(
                    DecodedTransfer(
                        log_index=decoded.log_index,
                        contract_address=canonical_contract,
                        from_address=decoded.from_address,
                        to_address=decoded.to_address,
                        raw_amount=raw_amount_str,
                        amount_usd=quantize_usdt_amount(decoded.raw_uint256, decimals),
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
                        log_index=decoded.log_index,
                        contract_address=decoded.contract_address,
                        from_address=decoded.from_address,
                        to_address=decoded.to_address,
                        raw_amount=raw_amount_str,
                        amount_usd=None,
                        raw_metadata={
                            "raw_amount": raw_amount_str,
                            "token_contract": decoded.contract_address,
                        },
                    )
                )
        return matched_usdt, non_usdt

    def _detect_native_bnb(
        self,
        ctx: _VerificationContext,
        primary_url: str,
        secondary_url: str,
        normalized_recipients: set[str],
    ) -> ReceiptVerificationResult:
        try:
            primary_tx = self._client.get_transaction(primary_url, ctx.txhash)
            secondary_tx = self._client.get_transaction(secondary_url, ctx.txhash)
        except BscRpcError as exc:
            return self._unavailable_result(ctx, exc)

        if primary_tx is None or secondary_tx is None:
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="Transaction missing from eth_getTransactionByHash on one or both nodes.",
            )

        primary_to_raw = primary_tx.get("to")
        secondary_to_raw = secondary_tx.get("to")
        try:
            primary_to = (
                normalize_evm_address(primary_to_raw)
                if primary_to_raw is not None
                else None
            )
            secondary_to = (
                normalize_evm_address(secondary_to_raw)
                if secondary_to_raw is not None
                else None
            )
            primary_value = parse_hex_int(
                primary_tx.get("value"), field_name="primary.tx.value"
            )
            secondary_value = parse_hex_int(
                secondary_tx.get("value"), field_name="secondary.tx.value"
            )
        except (BscRpcError, ValueError) as exc:
            return self._unavailable_result(ctx, exc)

        if primary_to != secondary_to or primary_value != secondary_value:
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="Transaction recipient or value diverged across nodes.",
            )

        if (
            primary_to is not None
            and primary_to in normalized_recipients
            and primary_value > 0
        ):
            primary_from_raw = primary_tx.get("from") or ""
            try:
                from_eip55 = to_eip55_address(normalize_evm_address(primary_from_raw))
            except ValueError:
                from_eip55 = str(primary_from_raw)
            return ctx.build_result(
                ReceiptOutcome.NATIVE_BNB,
                native_bnb_transfer=NativeBnbTransfer(
                    from_address=from_eip55,
                    to_address=to_eip55_address(primary_to),
                    value_wei=str(primary_value),
                ),
            )

        return ctx.build_result(ReceiptOutcome.WRONG_RECIPIENT)

    def verify_transaction(
        self,
        *,
        txhash: str,
        recipient_addresses: Iterable[str],
    ) -> ReceiptVerificationResult:
        """Verify and classify a BSC transaction via strict 2-of-2 dual-node consensus."""
        cleaned_txhash = txhash.strip().lower() if isinstance(txhash, str) else ""
        if not _BYTES32_HEX_RE.match(cleaned_txhash):
            raise ValueError(f"Invalid transaction hash: {txhash!r}")

        normalized_recipients = {
            normalize_evm_address(addr) for addr in recipient_addresses
        }
        ctx = _VerificationContext(txhash=cleaned_txhash)

        primary_url = self._client.primary_url
        secondary_url = self._client.secondary_url
        if not primary_url or not secondary_url:
            return ctx.build_result(
                ReceiptOutcome.RPC_UNAVAILABLE,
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
        except BscRpcError as exc:
            return self._unavailable_result(ctx, exc)

        ctx.safe_block = min(primary_health.safe_block, secondary_health.safe_block)

        if primary_receipt is None and secondary_receipt is None:
            return ctx.build_result(ReceiptOutcome.NOT_FOUND)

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
                return self._unavailable_result(ctx, exc)

            ctx.block_number = found_block_num
            if (
                found_block_num > missing_node_safe_block
                or found_block_num > ctx.safe_block
            ):
                return ctx.build_result(ReceiptOutcome.UNFINALIZED)
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="One RPC node returned a finalized-height receipt while the other returned null.",
            )

        try:
            parsed_primary = _parse_receipt(primary_receipt, "primary")
            parsed_secondary = _parse_receipt(secondary_receipt, "secondary")
        except BscRpcError as exc:
            return self._unavailable_result(ctx, exc)

        if (
            parsed_primary.block_number != parsed_secondary.block_number
            or parsed_primary.block_hash != parsed_secondary.block_hash
            or parsed_primary.status != parsed_secondary.status
            or parsed_primary.logs != parsed_secondary.logs
        ):
            return ctx.build_result(
                ReceiptOutcome.NODE_DIVERGENCE,
                error_detail="Primary and Secondary receipts diverged.",
            )

        ctx.block_number = parsed_primary.block_number
        ctx.block_hash = parsed_primary.block_hash
        ctx.status = parsed_primary.status

        if parsed_primary.block_number > ctx.safe_block:
            return ctx.build_result(ReceiptOutcome.UNFINALIZED)

        if parsed_primary.status not in (0, 1):
            return ctx.build_result(
                ReceiptOutcome.RPC_UNAVAILABLE,
                error_detail=f"Unexpected transaction receipt status: {parsed_primary.status}.",
            )

        block_time_or_result = self._fetch_agreed_block_time(
            ctx, primary_url, secondary_url
        )
        if isinstance(block_time_or_result, ReceiptVerificationResult):
            return block_time_or_result
        ctx.block_time = block_time_or_result

        if parsed_primary.status == 0:
            return ctx.build_result(ReceiptOutcome.REVERTED)

        matched_usdt, non_usdt = self._classify_transfers(
            parsed_primary.logs, normalized_recipients
        )
        if len(matched_usdt) == 1:
            return ctx.build_result(
                ReceiptOutcome.MATCHED_USDT, transfers=tuple(matched_usdt)
            )
        if len(matched_usdt) > 1:
            return ctx.build_result(
                ReceiptOutcome.MULTIPLE_USDT_LOGS, transfers=tuple(matched_usdt)
            )
        if non_usdt:
            return ctx.build_result(
                ReceiptOutcome.WRONG_TOKEN, non_usdt_transfers=tuple(non_usdt)
            )

        return self._detect_native_bnb(
            ctx, primary_url, secondary_url, normalized_recipients
        )
