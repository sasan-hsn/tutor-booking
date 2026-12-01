import itertools
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone as dt_timezone
from typing import Any, Callable, Iterable, Optional, Union

import requests
from django.conf import settings

from payments.eip55 import keccak_256

TRANSFER_TOPIC0 = "0x" + keccak_256(b"Transfer(address,address,uint256)").hex()
_HEX_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_RATE_LIMIT_RE = re.compile(
    r"rate.?limit|too many requests|requests? per second|quota", re.IGNORECASE
)
_BLOCK_RANGE_LIMIT_RE = re.compile(
    r"block.?range|max(?:imum)?\s+.*blocks?|range\s+too\s+(?:large|wide)|"
    r"more\s+than\s+\d+\s+results?|too\s+many\s+results?|log\s+response\s+size|"
    r"exceeds?\s+max|limit\s+exceeded|query\s+timeout",
    re.IGNORECASE,
)

TimeoutInput = Optional[Union[float, int, tuple[float, float]]]
RpcTransport = Callable[[str, dict[str, Any], tuple[float, float]], dict[str, Any]]


class BscRpcError(Exception):
    """Base exception for BSC JSON-RPC client failures."""


class BscRpcTransportError(BscRpcError):
    """Raised when an HTTP/socket transport failure or malformed HTTP response occurs."""

    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class BscRpcProtocolError(BscRpcError):
    """Raised when an RPC endpoint returns a malformed JSON-RPC envelope or value."""


class BscChainIdMismatchError(BscRpcError):
    """Raised when an RPC node reports an unexpected eth_chainId."""

    def __init__(self, url: str, *, expected: int, actual: int) -> None:
        super().__init__(
            f"RPC endpoint {url} reported chainId {actual}, expected {expected}."
        )
        self.url = url
        self.expected = expected
        self.actual = actual


class BscJsonRpcError(BscRpcError):
    """Raised when a JSON-RPC endpoint returns an explicit error object."""

    def __init__(
        self,
        *,
        code: Optional[int],
        message: str,
        data: Any = None,
        url: str = "",
    ) -> None:
        super().__init__(f"JSON-RPC error {code} from {url}: {message}")
        self.code = code
        self.message = message
        self.data = data
        self.url = url


class BscBlockRangeLimitError(BscJsonRpcError):
    """Raised when eth_getLogs exceeds the RPC provider's block-range or result limit."""


def _is_block_range_limit_error(exc: BscJsonRpcError) -> bool:
    msg = exc.message or ""
    if _RATE_LIMIT_RE.search(msg):
        return False
    if exc.code in (-32005, -32062):
        return True
    return bool(_BLOCK_RANGE_LIMIT_RE.search(msg))


def normalize_evm_address(raw_address: str) -> str:
    """Validate and lowercase a 42-character 0x EVM address."""
    cleaned = (raw_address or "").strip() if isinstance(raw_address, str) else ""
    if not _HEX_ADDRESS_RE.match(cleaned):
        raise ValueError(f"Invalid EVM address: {raw_address!r}")
    return cleaned.lower()


def pad_topic_address(raw_address: str) -> str:
    """Validate and left-pad a 20-byte EVM address into a 66-char lowercase topic."""
    normalized = normalize_evm_address(raw_address)
    return "0x" + ("0" * 24) + normalized[2:]


def parse_hex_int(value: Any, *, field_name: str = "value") -> int:
    """Parse an Ethereum JSON-RPC QUANTITY hex string (0x...) into a non-negative int."""
    if not isinstance(value, str) or not value.startswith(("0x", "0X")):
        raise BscRpcProtocolError(
            f"Expected 0x-prefixed hex quantity for {field_name}, got {value!r}."
        )
    try:
        parsed = int(value, 16)
    except ValueError as exc:
        raise BscRpcProtocolError(
            f"Invalid hex quantity for {field_name}: {value!r}."
        ) from exc
    if parsed < 0:
        raise BscRpcProtocolError(f"Negative hex quantity for {field_name}: {value!r}.")
    return parsed


def normalize_rpc_timeout(timeout: TimeoutInput = None) -> tuple[float, float]:
    """Normalize a timeout setting or override into a strict (connect, read) tuple."""
    raw = settings.BSC_RPC_TIMEOUT_SECONDS if timeout is None else timeout
    if isinstance(raw, tuple):
        if len(raw) != 2:
            raise ValueError("Timeout tuple must contain exactly (connect, read).")
        connect_timeout, read_timeout = float(raw[0]), float(raw[1])
    else:
        scalar = float(raw)
        connect_timeout = min(3.0, scalar)
        read_timeout = scalar

    if connect_timeout <= 0 or read_timeout <= 0:
        raise ValueError("RPC timeouts must be positive.")
    return (connect_timeout, read_timeout)


class RequestsJsonRpcTransport:
    """Default requests.Session-backed JSON-RPC 2.0 HTTP POST transport."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()

    def __call__(
        self,
        url: str,
        payload: dict[str, Any],
        timeout: TimeoutInput = None,
    ) -> dict[str, Any]:
        resolved_timeout = normalize_rpc_timeout(timeout)
        try:
            response = self._session.post(
                url,
                json=payload,
                timeout=resolved_timeout,
                headers={"Content-Type": "application/json"},
            )
        except requests.RequestException as exc:
            raise BscRpcTransportError(
                f"RPC transport request failed for {url}: {exc}"
            ) from exc

        if response.status_code != 200:
            raise BscRpcTransportError(
                f"RPC HTTP {response.status_code} from {url}",
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise BscRpcTransportError(
                f"RPC returned invalid JSON from {url}: {exc}"
            ) from exc

        if not isinstance(data, dict):
            raise BscRpcTransportError(
                f"RPC returned non-object JSON payload from {url}."
            )
        return data


@dataclass(frozen=True)
class NodeHealth:
    """Snapshot of a BSC RPC node's validated chain ID and hybrid finality state."""

    url: str
    chain_id: int
    latest_block: int
    finalized_block: Optional[int]
    safe_block: int
    used_finalized_tag: bool


class BscRpcClient:
    """Dual-node BSC JSON-RPC 2.0 client with cached chainId validation and replaceable transport."""

    def __init__(
        self,
        *,
        primary_url: Optional[str] = None,
        secondary_url: Optional[str] = None,
        read_fallback_url: Optional[str] = None,
        timeout: TimeoutInput = None,
        chain_id: Optional[int] = None,
        min_confirmations: Optional[int] = None,
        transport: Optional[RpcTransport] = None,
    ) -> None:
        self._primary_url = primary_url
        self._secondary_url = secondary_url
        self._read_fallback_url = read_fallback_url
        self._timeout = timeout
        self._chain_id = chain_id
        self._min_confirmations = min_confirmations
        self._transport: RpcTransport = (
            transport if transport is not None else RequestsJsonRpcTransport()
        )
        self._id_counter = itertools.count(1)
        self._lock = threading.Lock()
        self._verified_chain_endpoints: set[tuple[str, int]] = set()

    def _resolve_url(self, override: Optional[str], setting_name: str) -> str:
        raw = getattr(settings, setting_name) if override is None else override
        return raw.strip()

    @property
    def primary_url(self) -> str:
        return self._resolve_url(self._primary_url, "BSC_RPC_PRIMARY_URL")

    @property
    def secondary_url(self) -> str:
        return self._resolve_url(self._secondary_url, "BSC_RPC_SECONDARY_URL")

    @property
    def read_fallback_url(self) -> str:
        return self._resolve_url(self._read_fallback_url, "BSC_RPC_READ_FALLBACK_URL")

    @property
    def chain_id(self) -> int:
        return int(settings.BSC_CHAIN_ID if self._chain_id is None else self._chain_id)

    @property
    def min_confirmations(self) -> int:
        return int(
            settings.BSC_MIN_CONFIRMATIONS
            if self._min_confirmations is None
            else self._min_confirmations
        )

    def _raw_call(self, endpoint_url: str, method: str, params: list[Any]) -> Any:
        url = (endpoint_url or "").strip()
        if not url:
            raise BscRpcTransportError("RPC endpoint URL is not configured.")

        req_id = next(self._id_counter)
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        }
        timeout = normalize_rpc_timeout(self._timeout)
        response = self._transport(url, payload, timeout)
        if not isinstance(response, dict):
            raise BscRpcProtocolError(
                f"Expected dict JSON-RPC response from {url}, got {type(response).__name__}."
            )

        if "id" in response and response["id"] is not None and response["id"] != req_id:
            raise BscRpcProtocolError(
                f"JSON-RPC response id mismatch from {url}: expected {req_id}, got {response['id']!r}."
            )

        if response.get("error") is not None:
            err = response["error"]
            if isinstance(err, dict):
                raise BscJsonRpcError(
                    code=err.get("code"),
                    message=str(err.get("message") or "Unknown JSON-RPC error"),
                    data=err.get("data"),
                    url=url,
                )
            raise BscJsonRpcError(code=None, message=str(err), url=url)

        if "result" not in response:
            raise BscRpcProtocolError(
                f"JSON-RPC response from {url} missing 'result' field."
            )
        return response["result"]

    def ensure_chain_id(self, endpoint_url: str) -> int:
        """Validate and cache eth_chainId == expected chain_id once per client instance."""
        url = (endpoint_url or "").strip()
        expected = self.chain_id
        cache_key = (url, expected)
        with self._lock:
            if cache_key in self._verified_chain_endpoints:
                return expected

        raw_chain_id = self._raw_call(url, "eth_chainId", [])
        actual = parse_hex_int(raw_chain_id, field_name="eth_chainId")
        if actual != expected:
            raise BscChainIdMismatchError(url, expected=expected, actual=actual)

        with self._lock:
            self._verified_chain_endpoints.add(cache_key)
        return actual

    def call(self, endpoint_url: str, method: str, params: list[Any]) -> Any:
        """Execute a JSON-RPC method after ensuring endpoint chainId is validated."""
        self.ensure_chain_id(endpoint_url)
        return self._raw_call(endpoint_url, method, params)

    def _call_dict_or_none(
        self,
        endpoint_url: str,
        method: str,
        params: list[Any],
        *,
        label: str,
    ) -> Optional[dict[str, Any]]:
        result = self.call(endpoint_url, method, params)
        if result is not None and not isinstance(result, dict):
            raise BscRpcProtocolError(
                f"Expected dict or null {label} from {endpoint_url}, got {type(result).__name__}."
            )
        return result

    def get_transaction_receipt(
        self, endpoint_url: str, txhash: str
    ) -> Optional[dict[str, Any]]:
        return self._call_dict_or_none(
            endpoint_url, "eth_getTransactionReceipt", [txhash], label="receipt"
        )

    def get_block_by_number(
        self,
        endpoint_url: str,
        block_tag_or_number: Union[int, str],
        *,
        full_transactions: bool = False,
    ) -> Optional[dict[str, Any]]:
        block_param = (
            hex(block_tag_or_number)
            if isinstance(block_tag_or_number, int)
            else block_tag_or_number
        )
        return self._call_dict_or_none(
            endpoint_url,
            "eth_getBlockByNumber",
            [block_param, full_transactions],
            label="block",
        )

    def probe_node(self, endpoint_url: str) -> NodeHealth:
        """Validate chainId and compute hybrid finality safe_block for one endpoint."""
        url = (endpoint_url or "").strip()
        validated_chain_id = self.ensure_chain_id(url)

        finalized_block: Optional[int] = None
        try:
            finalized_obj = self.get_block_by_number(url, "finalized")
        except BscJsonRpcError:
            finalized_obj = None

        if finalized_obj is not None and finalized_obj.get("number") is not None:
            finalized_block = parse_hex_int(
                finalized_obj.get("number"), field_name="finalized.number"
            )

        latest_obj = self.get_block_by_number(url, "latest")
        if latest_obj is None:
            raise BscRpcProtocolError(
                f"RPC endpoint {url} returned null for 'latest' block."
            )
        latest_block = parse_hex_int(
            latest_obj.get("number"), field_name="latest.number"
        )
        depth_safe = max(0, latest_block - self.min_confirmations)

        if finalized_block is not None:
            safe_block = min(finalized_block, depth_safe)
            used_finalized_tag = True
        else:
            safe_block = depth_safe
            used_finalized_tag = False

        return NodeHealth(
            url=url,
            chain_id=validated_chain_id,
            latest_block=latest_block,
            finalized_block=finalized_block,
            safe_block=safe_block,
            used_finalized_tag=used_finalized_tag,
        )

    def get_safe_block(self, endpoint_url: Optional[str] = None) -> int:
        target_url = self.primary_url if endpoint_url is None else endpoint_url
        return self.probe_node(target_url).safe_block

    def get_transaction(
        self, endpoint_url: str, txhash: str
    ) -> Optional[dict[str, Any]]:
        return self._call_dict_or_none(
            endpoint_url, "eth_getTransactionByHash", [txhash], label="transaction"
        )

    def _ordered_endpoints(self) -> list[str]:
        candidates = [self.primary_url, self.secondary_url, self.read_fallback_url]
        unique_endpoints: list[str] = []
        for url in candidates:
            if url and url not in unique_endpoints:
                unique_endpoints.append(url)
        return unique_endpoints

    def get_block_timestamp(self, block_number: int) -> Optional[datetime]:
        """
        Fetch the UTC timestamp for `block_number` across configured RPC endpoints
        (primary -> secondary -> read_fallback). Returns None if nodes return null
        or omit timestamp.
        """
        endpoints = self._ordered_endpoints()
        if not endpoints:
            raise BscRpcTransportError(
                "No BSC RPC endpoints are configured for eth_getBlockByNumber."
            )

        last_rpc_error: Optional[BscRpcError] = None
        for url in endpoints:
            try:
                block_obj = self.get_block_by_number(url, block_number)
            except BscRpcError as exc:
                last_rpc_error = exc
                continue
            if block_obj is None:
                continue
            raw_ts = block_obj.get("timestamp")
            if raw_ts is None:
                continue
            ts_int = parse_hex_int(raw_ts, field_name="block.timestamp")
            return datetime.fromtimestamp(ts_int, tz=dt_timezone.utc)

        if last_rpc_error is not None:
            raise last_rpc_error
        return None

    def get_transfer_logs(
        self,
        *,
        from_block: int,
        to_block: int,
        addresses: Iterable[str],
        contract_address: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Query eth_getLogs for ERC-20 Transfer logs to monitored addresses with failover."""
        if from_block < 0 or to_block < 0 or from_block > to_block:
            raise ValueError(
                f"Invalid block range [{from_block}, {to_block}] for eth_getLogs."
            )

        padded_topics = sorted({pad_topic_address(addr) for addr in addresses})
        if not padded_topics:
            return []

        raw_contract = (
            settings.BSC_USDT_CONTRACT_ADDRESS
            if contract_address is None
            else contract_address
        )
        normalized_contract = normalize_evm_address(raw_contract)

        filter_obj = {
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
            "address": normalized_contract,
            "topics": [TRANSFER_TOPIC0, None, padded_topics],
        }

        endpoints = self._ordered_endpoints()
        if not endpoints:
            raise BscRpcTransportError(
                "No BSC RPC endpoints are configured for eth_getLogs."
            )

        range_error: Optional[BscBlockRangeLimitError] = None
        last_error: Optional[BscRpcError] = None

        for url in endpoints:
            try:
                result = self.call(url, "eth_getLogs", [filter_obj])
                if not isinstance(result, list) or not all(
                    isinstance(item, dict) for item in result
                ):
                    raise BscRpcProtocolError(
                        f"Expected list of log objects from eth_getLogs on {url}."
                    )
                return result
            except BscJsonRpcError as exc:
                if _is_block_range_limit_error(exc):
                    range_error = BscBlockRangeLimitError(
                        code=exc.code,
                        message=exc.message,
                        data=exc.data,
                        url=exc.url,
                    )
                else:
                    last_error = exc
            except BscRpcError as exc:
                last_error = exc

        if range_error is not None:
            raise range_error
        assert last_error is not None
        raise last_error
