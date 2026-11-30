from unittest.mock import MagicMock

import requests
from django.test import SimpleTestCase, override_settings

from payments.eip55 import keccak_256
from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscBlockRangeLimitError,
    BscChainIdMismatchError,
    BscJsonRpcError,
    BscRpcClient,
    BscRpcProtocolError,
    BscRpcTransportError,
    RequestsJsonRpcTransport,
    pad_topic_address,
)


class RequestsJsonRpcTransportTests(SimpleTestCase):
    def test_posts_json_rpc_payload_with_connect_read_timeout_and_parses_response(self):
        session = MagicMock(spec=requests.Session)
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": "0x38"}
        session.post.return_value = response

        transport = RequestsJsonRpcTransport(session=session)
        payload = {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}
        result = transport("https://rpc.example.com", payload, (3.0, 8.0))

        self.assertEqual(result, {"jsonrpc": "2.0", "id": 1, "result": "0x38"})
        session.post.assert_called_once_with(
            "https://rpc.example.com",
            json=payload,
            timeout=(3.0, 8.0),
            headers={"Content-Type": "application/json"},
        )

    @override_settings(BSC_RPC_TIMEOUT_SECONDS=12.5)
    def test_normalizes_scalar_timeout_from_settings_and_maps_transport_errors(self):
        session = MagicMock(spec=requests.Session)
        session.post.side_effect = requests.Timeout("read timed out")

        transport = RequestsJsonRpcTransport(session=session)
        payload = {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}

        with self.assertRaises(BscRpcTransportError):
            transport("https://rpc.example.com", payload, None)

        _, kwargs = session.post.call_args
        self.assertEqual(kwargs["timeout"], (3.0, 12.5))

    def test_maps_non_200_http_and_invalid_json_to_transport_error(self):
        session = MagicMock(spec=requests.Session)
        bad_status_resp = MagicMock()
        bad_status_resp.status_code = 502
        bad_status_resp.text = "Bad Gateway"
        session.post.return_value = bad_status_resp

        transport = RequestsJsonRpcTransport(session=session)
        payload = {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}
        with self.assertRaises(BscRpcTransportError):
            transport("https://rpc.example.com", payload, (3.0, 8.0))

        bad_json_resp = MagicMock()
        bad_json_resp.status_code = 200
        bad_json_resp.json.side_effect = ValueError("No JSON")
        session.post.return_value = bad_json_resp
        with self.assertRaises(BscRpcTransportError):
            transport("https://rpc.example.com", payload, (3.0, 8.0))


class BscRpcClientChainIdAndProtocolTests(SimpleTestCase):
    PRIMARY_URL = "https://primary.bsc.local"
    SECONDARY_URL = "https://secondary.bsc.local"

    def test_validates_and_caches_chain_id_once_per_endpoint_lifecycle(self):
        calls: list[tuple[str, str]] = []

        def fake_transport(url, payload, timeout):
            method = payload["method"]
            calls.append((url, method))
            if method == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            if method == "eth_getTransactionReceipt":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": None}
            raise AssertionError(f"Unexpected method {method}")

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            chain_id=56,
            transport=fake_transport,
        )
        txhash = "0x" + "a" * 64
        self.assertIsNone(client.get_transaction_receipt(self.PRIMARY_URL, txhash))
        self.assertIsNone(client.get_transaction_receipt(self.PRIMARY_URL, txhash))

        chain_id_calls = [c for c in calls if c == (self.PRIMARY_URL, "eth_chainId")]
        self.assertEqual(len(chain_id_calls), 1)

        # Independent endpoint validates chainId independently once
        self.assertIsNone(client.get_transaction_receipt(self.SECONDARY_URL, txhash))
        self.assertIsNone(client.get_transaction_receipt(self.SECONDARY_URL, txhash))
        sec_chain_calls = [c for c in calls if c == (self.SECONDARY_URL, "eth_chainId")]
        self.assertEqual(len(sec_chain_calls), 1)

    def test_wrong_chain_id_raises_mismatch_error_and_is_not_cached(self):
        responses = iter(["0x1", "0x38"])
        calls: list[str] = []

        def fake_transport(url, payload, timeout):
            calls.append(payload["method"])
            if payload["method"] == "eth_chainId":
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": next(responses),
                }
            return {"jsonrpc": "2.0", "id": payload["id"], "result": None}

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            chain_id=56,
            transport=fake_transport,
        )
        txhash = "0x" + "b" * 64

        with self.assertRaises(BscChainIdMismatchError):
            client.get_transaction_receipt(self.PRIMARY_URL, txhash)

        # Must re-check eth_chainId on next attempt because failed check was not cached
        self.assertIsNone(client.get_transaction_receipt(self.PRIMARY_URL, txhash))
        self.assertEqual(
            calls, ["eth_chainId", "eth_chainId", "eth_getTransactionReceipt"]
        )

    def test_transient_chain_id_failure_is_not_cached_and_distinguished_from_mismatch(
        self,
    ):
        attempts = 0

        def fake_transport(url, payload, timeout):
            nonlocal attempts
            attempts += 1
            if payload["method"] == "eth_chainId" and attempts == 1:
                raise BscRpcTransportError("connection reset")
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            return {"jsonrpc": "2.0", "id": payload["id"], "result": None}

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            chain_id=56,
            transport=fake_transport,
        )
        txhash = "0x" + "c" * 64

        with self.assertRaises(BscRpcTransportError) as ctx:
            client.get_transaction_receipt(self.PRIMARY_URL, txhash)
        self.assertNotIsInstance(ctx.exception, BscChainIdMismatchError)

        # Next attempt re-queries eth_chainId and succeeds
        self.assertIsNone(client.get_transaction_receipt(self.PRIMARY_URL, txhash))

    def test_json_rpc_error_and_malformed_envelope_raise_typed_errors(self):
        def error_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "error": {"code": -32000, "message": "execution error"},
            }

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            chain_id=56,
            transport=error_transport,
        )
        with self.assertRaises(BscJsonRpcError) as err_ctx:
            client.get_transaction_receipt(self.PRIMARY_URL, "0x" + "d" * 64)
        self.assertEqual(err_ctx.exception.code, -32000)

        def missing_result_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            return {"jsonrpc": "2.0", "id": payload["id"]}

        bad_client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            chain_id=56,
            transport=missing_result_transport,
        )
        with self.assertRaises(BscRpcProtocolError):
            bad_client.get_transaction_receipt(self.PRIMARY_URL, "0x" + "d" * 64)


class BscRpcClientHybridFinalityTests(SimpleTestCase):
    PRIMARY_URL = "https://primary.bsc.local"
    SECONDARY_URL = "https://secondary.bsc.local"

    @override_settings(BSC_MIN_CONFIRMATIONS=15)
    def test_hybrid_finality_takes_minimum_of_finalized_and_confirmation_depth(self):
        # Case 1: finalized (4096) < latest - 15 (4101) -> 4096
        def finalized_lower_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            tag = payload["params"][0]
            if tag == "finalized":
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"number": hex(4096)},
                }
            if tag == "latest":
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"number": hex(4116)},
                }
            raise AssertionError(f"Unexpected tag {tag}")

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=finalized_lower_transport,
        )
        health = client.probe_node(self.PRIMARY_URL)
        self.assertEqual(health.safe_block, 4096)
        self.assertEqual(health.finalized_block, 4096)
        self.assertEqual(health.latest_block, 4116)
        self.assertTrue(health.used_finalized_tag)

        # Case 2: finalized (4110) > latest - 15 (4101) -> 4101
        def depth_lower_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            tag = payload["params"][0]
            num = 4110 if tag == "finalized" else 4116
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"number": hex(num)},
            }

        client2 = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=depth_lower_transport,
        )
        self.assertEqual(client2.get_safe_block(), 4101)

    @override_settings(BSC_MIN_CONFIRMATIONS=15)
    def test_falls_back_to_confirmation_depth_when_finalized_rejected_or_null(self):
        for finalized_response in (
            {"error": {"code": -32602, "message": "invalid block tag finalized"}},
            {"result": None},
            {"result": {"number": None}},
        ):
            with self.subTest(finalized_response=finalized_response):

                def fake_transport(url, payload, timeout, resp=finalized_response):
                    if payload["method"] == "eth_chainId":
                        return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
                    tag = payload["params"][0]
                    if tag == "finalized":
                        return {"jsonrpc": "2.0", "id": payload["id"], **resp}
                    if tag == "latest":
                        return {
                            "jsonrpc": "2.0",
                            "id": payload["id"],
                            "result": {"number": hex(1000)},
                        }
                    raise AssertionError(f"Unexpected tag {tag}")

                client = BscRpcClient(
                    primary_url=self.PRIMARY_URL,
                    secondary_url=self.SECONDARY_URL,
                    transport=fake_transport,
                )
                health = client.probe_node(self.PRIMARY_URL)
                self.assertEqual(health.safe_block, 985)
                self.assertIsNone(health.finalized_block)
                self.assertFalse(health.used_finalized_tag)

    def test_finalized_transport_error_does_not_silently_fallback(self):
        def failing_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            if payload["params"][0] == "finalized":
                raise BscRpcTransportError("timeout on finalized")
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"number": hex(1000)},
            }

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=failing_transport,
        )
        with self.assertRaises(BscRpcTransportError):
            client.probe_node(self.PRIMARY_URL)


class BscRpcClientGetTransferLogsTests(SimpleTestCase):
    PRIMARY_URL = "https://primary.bsc.local"
    SECONDARY_URL = "https://secondary.bsc.local"
    FALLBACK_URL = "https://fallback.bsc.local"
    ADDR_1 = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    ADDR_2 = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"

    def test_transfer_topic0_matches_keccak_256_of_erc20_transfer_event(self):
        expected = "0x" + keccak_256(b"Transfer(address,address,uint256)").hex()
        self.assertEqual(TRANSFER_TOPIC0, expected)
        self.assertEqual(
            TRANSFER_TOPIC0,
            "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
        )

    def test_empty_addresses_short_circuits_without_rpc_calls(self):
        called = False

        def never_called_transport(url, payload, timeout):
            nonlocal called
            called = True
            return {}

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=never_called_transport,
        )
        logs = client.get_transfer_logs(from_block=100, to_block=200, addresses=[])
        self.assertEqual(logs, [])
        self.assertFalse(called)

    def test_invalid_address_rejected_and_valid_addresses_padded_to_66_char_lowercase_topics(
        self,
    ):
        captured_params = []

        def fake_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            captured_params.append(payload["params"])
            return {"jsonrpc": "2.0", "id": payload["id"], "result": []}

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=fake_transport,
        )

        with self.assertRaises(ValueError):
            client.get_transfer_logs(
                from_block=100, to_block=200, addresses=["0xnotvalid"]
            )

        client.get_transfer_logs(
            from_block=100,
            to_block=150,
            addresses=[f" {self.ADDR_1} ", self.ADDR_2.upper().replace("0X", "0x")],
        )
        self.assertEqual(len(captured_params), 1)
        filter_obj = captured_params[0][0]
        self.assertEqual(filter_obj["fromBlock"], "0x64")
        self.assertEqual(filter_obj["toBlock"], "0x96")
        self.assertEqual(
            filter_obj["address"],
            "0x55d398326f99059ff775485246999027b3197955",
        )
        topics = filter_obj["topics"]
        self.assertEqual(topics[0], TRANSFER_TOPIC0)
        self.assertIsNone(topics[1])
        expected_padded = sorted(
            [
                pad_topic_address(self.ADDR_1),
                pad_topic_address(self.ADDR_2),
            ]
        )
        self.assertEqual(topics[2], expected_padded)
        for topic in topics[2]:
            self.assertEqual(len(topic), 66)
            self.assertEqual(topic, topic.lower())

    def test_failover_primary_to_secondary_to_read_fallback(self):
        attempts: list[str] = []
        expected_log = {"transactionHash": "0x" + "1" * 64, "logIndex": "0x0"}

        def fake_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            attempts.append(url)
            if url == self.PRIMARY_URL:
                raise BscRpcTransportError("primary 429", status_code=429)
            if url == self.SECONDARY_URL:
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {"code": -32000, "message": "internal node error"},
                }
            if url == self.FALLBACK_URL:
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": [expected_log],
                }
            raise AssertionError(f"Unexpected URL {url}")

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            read_fallback_url=self.FALLBACK_URL,
            transport=fake_transport,
        )
        logs = client.get_transfer_logs(
            from_block=100, to_block=200, addresses=[self.ADDR_1]
        )
        self.assertEqual(logs, [expected_log])
        self.assertEqual(
            attempts, [self.PRIMARY_URL, self.SECONDARY_URL, self.FALLBACK_URL]
        )

    def test_block_range_limit_error_preserved_across_failover(self):
        def fake_transport(url, payload, timeout):
            if payload["method"] == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            if url == self.PRIMARY_URL:
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {
                        "code": -32005,
                        "message": "limit exceeded: exceed maximum block range: 5000",
                    },
                }
            if url == self.SECONDARY_URL:
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {
                        "code": -32000,
                        "message": "query returned more than 10000 results",
                    },
                }
            raise BscRpcTransportError("fallback timed out")

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            read_fallback_url=self.FALLBACK_URL,
            transport=fake_transport,
        )
        with self.assertRaises(BscBlockRangeLimitError):
            client.get_transfer_logs(
                from_block=100, to_block=5000, addresses=[self.ADDR_1]
            )
