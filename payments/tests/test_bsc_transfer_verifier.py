from datetime import datetime, timezone
from decimal import Decimal

from django.test import SimpleTestCase

from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscRpcClient,
    BscRpcTransportError,
    pad_topic_address,
)
from payments.providers.crypto_usdt.verifier import (
    BscTransferVerifier,
    ReceiptOutcome,
)

PRIMARY_URL = "https://primary.bsc.local"
SECONDARY_URL = "https://secondary.bsc.local"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
RECIPIENT = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
SENDER = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"
TXHASH = "0x" + "ab" * 32
BLOCK_HASH = "0x" + "cd" * 32

pad_addr = pad_topic_address


def encode_uint256(value: int) -> str:
    return "0x" + f"{value:064x}"


def build_node_transport(primary_data: dict, secondary_data: dict):
    nodes = {PRIMARY_URL: primary_data, SECONDARY_URL: secondary_data}

    def transport(url, payload, timeout):
        node = nodes[url]
        method = payload["method"]
        params = payload["params"]
        if method == "eth_chainId":
            val = node.get("chain_id", "0x38")
            if isinstance(val, Exception):
                raise val
            return {"jsonrpc": "2.0", "id": payload["id"], "result": val}
        if method == "eth_getBlockByNumber":
            tag = params[0]
            blocks = node.get("blocks", {})
            val = blocks.get(tag)
            if isinstance(val, Exception):
                raise val
            if isinstance(val, dict) and "error" in val:
                return {"jsonrpc": "2.0", "id": payload["id"], "error": val["error"]}
            return {"jsonrpc": "2.0", "id": payload["id"], "result": val}
        if method == "eth_getTransactionReceipt":
            val = node.get("receipt")
            if isinstance(val, Exception):
                raise val
            return {"jsonrpc": "2.0", "id": payload["id"], "result": val}
        if method == "eth_getTransactionByHash":
            val = node.get("tx")
            if isinstance(val, Exception):
                raise val
            return {"jsonrpc": "2.0", "id": payload["id"], "result": val}
        raise AssertionError(f"Unexpected RPC method {method}")

    return transport


class BscTransferVerifierHappyPathAndQuantizationTests(SimpleTestCase):
    def test_verifies_single_usdt_transfer_across_nodes_with_canonical_log_comparison(
        self,
    ):
        block_ts = 1764480000
        tx_block = 50000000
        raw_amount = 20_005_000_000_000_000_000  # 20.005 USDT -> 20.00 USD

        primary_log = {
            "logIndex": "0x2",
            "address": USDT_CONTRACT.lower(),
            "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
            "data": encode_uint256(raw_amount),
            "removed": False,
            "blockTimestamp": hex(block_ts),  # extra provider-specific field
        }
        secondary_log = {
            "logIndex": "0x2",
            "address": USDT_CONTRACT.upper().replace("0X", "0x"),
            "topics": [
                TRANSFER_TOPIC0.upper().replace("0X", "0x"),
                pad_addr(SENDER).upper().replace("0X", "0x"),
                pad_addr(RECIPIENT),
            ],
            "data": encode_uint256(raw_amount).upper().replace("0X", "0x"),
            # omitted "removed" must match removed=False
        }

        primary = {
            "blocks": {
                "finalized": {"number": hex(tx_block + 5)},
                "latest": {"number": hex(tx_block + 25)},
                hex(tx_block): {
                    "number": hex(tx_block),
                    "hash": BLOCK_HASH,
                    "timestamp": hex(block_ts),
                },
            },
            "receipt": {
                "blockNumber": hex(tx_block),
                "blockHash": BLOCK_HASH.lower(),
                "status": "0x1",
                "logs": [primary_log],
            },
        }
        secondary = {
            "blocks": {
                "finalized": {"number": hex(tx_block + 5)},
                "latest": {"number": hex(tx_block + 25)},
                hex(tx_block): {
                    "number": hex(tx_block),
                    "hash": BLOCK_HASH.upper().replace("0X", "0x"),
                    "timestamp": hex(block_ts),
                },
            },
            "receipt": {
                "blockNumber": hex(tx_block),
                "blockHash": BLOCK_HASH.upper().replace("0X", "0x"),
                "status": "0x1",
                "logs": [secondary_log],
            },
        }

        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(primary, secondary),
        )
        verifier = BscTransferVerifier(client=client)
        result = verifier.verify_transaction(
            txhash=TXHASH.upper().replace("0X", "0x"),
            recipient_addresses=[RECIPIENT.lower()],
        )

        self.assertEqual(result.outcome, ReceiptOutcome.MATCHED_USDT)
        self.assertEqual(result.txhash, TXHASH)
        self.assertEqual(result.block_number, tx_block)
        self.assertEqual(result.block_hash, BLOCK_HASH)
        self.assertEqual(
            result.block_time, datetime.fromtimestamp(block_ts, tz=timezone.utc)
        )
        self.assertEqual(result.status, 1)
        self.assertEqual(len(result.transfers), 1)

        transfer = result.transfers[0]
        self.assertEqual(transfer.log_index, 2)
        self.assertEqual(transfer.to_address, RECIPIENT)
        self.assertEqual(transfer.from_address, SENDER)
        self.assertEqual(transfer.amount_usd, Decimal("20.00"))
        self.assertEqual(transfer.raw_amount, str(raw_amount))
        self.assertEqual(
            transfer.raw_metadata,
            {
                "raw_amount": str(raw_amount),
                "token_decimals": 18,
                "token_symbol": "USDT",
                "token_contract": USDT_CONTRACT,
                "peg_assumption": "1_USDT_EQ_1_USD",
            },
        )

    def test_quantizes_18_decimal_and_large_uint256_strictly_round_down(self):
        cases = [
            (19_999_999_999_999_999_999, Decimal("19.99")),
            (20_005_000_000_000_000_000, Decimal("20.00")),
            (20_010_000_000_000_000_000, Decimal("20.01")),
            (999_999_999_999_999_999, Decimal("0.99")),
            # 70-digit uint256 exceeding Python's default 28-digit Decimal precision
            (
                1234567890123456789012345678901234567890123456789012_999999999999999999,
                Decimal("1234567890123456789012345678901234567890123456789012.99"),
            ),
        ]
        for raw_amount, expected_usd in cases:
            with self.subTest(raw_amount=raw_amount):
                tx_block = 1000
                node = {
                    "blocks": {
                        "finalized": {"number": hex(1010)},
                        "latest": {"number": hex(1030)},
                        hex(tx_block): {
                            "number": hex(tx_block),
                            "hash": BLOCK_HASH,
                            "timestamp": hex(1764480000),
                        },
                    },
                    "receipt": {
                        "blockNumber": hex(tx_block),
                        "blockHash": BLOCK_HASH,
                        "status": "0x1",
                        "logs": [
                            {
                                "logIndex": "0x0",
                                "address": USDT_CONTRACT,
                                "topics": [
                                    TRANSFER_TOPIC0,
                                    pad_addr(SENDER),
                                    pad_addr(RECIPIENT),
                                ],
                                "data": encode_uint256(raw_amount),
                            }
                        ],
                    },
                }
                client = BscRpcClient(
                    primary_url=PRIMARY_URL,
                    secondary_url=SECONDARY_URL,
                    transport=build_node_transport(node, node),
                )
                result = BscTransferVerifier(client=client).verify_transaction(
                    txhash=TXHASH,
                    recipient_addresses=[RECIPIENT],
                )
                self.assertEqual(result.outcome, ReceiptOutcome.MATCHED_USDT)
                self.assertEqual(result.transfers[0].amount_usd, expected_usd)
                self.assertEqual(result.transfers[0].raw_amount, str(raw_amount))


class BscTransferVerifierClassificationTests(SimpleTestCase):
    OTHER_TOKEN = "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
    UNRELATED_RECIPIENT = "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB"

    def _base_node(self, *, status="0x1", logs=None, tx=None, tx_block=1000):
        return {
            "blocks": {
                "finalized": {"number": hex(tx_block + 5)},
                "latest": {"number": hex(tx_block + 25)},
                hex(tx_block): {
                    "number": hex(tx_block),
                    "hash": BLOCK_HASH,
                    "timestamp": hex(1764480000),
                },
            },
            "receipt": {
                "blockNumber": hex(tx_block),
                "blockHash": BLOCK_HASH,
                "status": status,
                "logs": logs or [],
            },
            "tx": tx,
        }

    def _spy_get_tx_transport(self, node: dict):
        state = {"called": False}
        base_transport = build_node_transport(node, node)

        def spy_transport(url, payload, timeout):
            if payload["method"] == "eth_getTransactionByHash":
                state["called"] = True
            return base_transport(url, payload, timeout)

        return spy_transport, state

    def test_ignores_removed_and_malformed_logs_and_does_not_call_get_tx_on_match(self):
        valid_log = {
            "logIndex": "0x5",
            "address": USDT_CONTRACT,
            "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
            "data": encode_uint256(25_000_000_000_000_000_000),
        }
        malformed_logs = [
            {**valid_log, "logIndex": "0x0", "removed": True},
            {
                "logIndex": "0x1",
                "address": USDT_CONTRACT,
                "topics": [
                    TRANSFER_TOPIC0,
                    pad_addr(SENDER),
                    pad_addr(RECIPIENT),
                    encode_uint256(1),
                ],
                "data": "0x",
            },
            {
                "logIndex": "0x2",
                "address": USDT_CONTRACT,
                "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
                "data": "0x1234",
            },
            {
                "logIndex": "0x3",
                "address": USDT_CONTRACT,
                "topics": [
                    TRANSFER_TOPIC0,
                    pad_addr(SENDER),
                    "0x" + ("1" * 24) + RECIPIENT[2:].lower(),
                ],
                "data": encode_uint256(10_000_000_000_000_000_000),
            },
            valid_log,
        ]
        node = self._base_node(logs=malformed_logs)
        spy_transport, state = self._spy_get_tx_transport(node)

        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=spy_transport,
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.MATCHED_USDT)
        self.assertEqual(len(result.transfers), 1)
        self.assertEqual(result.transfers[0].log_index, 5)
        self.assertEqual(result.transfers[0].amount_usd, Decimal("25.00"))
        self.assertFalse(state["called"])

    def test_reverted_status_zero_returns_reverted_without_bnb_lookup(self):
        node = self._base_node(status="0x0", logs=[])
        spy_transport, state = self._spy_get_tx_transport(node)

        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=spy_transport,
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.REVERTED)
        self.assertEqual(result.status, 0)
        self.assertFalse(state["called"])

    def test_multi_log_usdt_returns_all_transfers_without_summing(self):
        logs = [
            {
                "logIndex": "0x4",
                "address": USDT_CONTRACT,
                "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
                "data": encode_uint256(30_000_000_000_000_000_000),
            },
            {
                "logIndex": "0x1",
                "address": USDT_CONTRACT,
                "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
                "data": encode_uint256(10_000_000_000_000_000_000),
            },
        ]
        node = self._base_node(logs=logs)
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(node, node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.MULTIPLE_USDT_LOGS)
        self.assertEqual([t.log_index for t in result.transfers], [1, 4])
        self.assertEqual(
            [t.amount_usd for t in result.transfers],
            [Decimal("10.00"), Decimal("30.00")],
        )

    def test_non_usdt_erc20_transfer_classified_as_wrong_token(self):
        logs = [
            {
                "logIndex": "0x0",
                "address": self.OTHER_TOKEN,
                "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
                "data": encode_uint256(50_000_000_000_000_000_000),
            }
        ]
        node = self._base_node(logs=logs)
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(node, node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.WRONG_TOKEN)
        self.assertEqual(len(result.non_usdt_transfers), 1)
        self.assertEqual(
            result.non_usdt_transfers[0].contract_address, self.OTHER_TOKEN.lower()
        )
        self.assertIsNone(result.non_usdt_transfers[0].amount_usd)

    def test_native_bnb_detection_and_null_to_contract_creation_guard(self):
        bnb_node = self._base_node(
            logs=[],
            tx={
                "from": SENDER.lower(),
                "to": RECIPIENT.lower(),
                "value": hex(250_000_000_000_000_000),
            },
        )
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(bnb_node, bnb_node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.NATIVE_BNB)
        self.assertIsNotNone(result.native_bnb_transfer)
        self.assertEqual(result.native_bnb_transfer.to_address, RECIPIENT)
        self.assertEqual(result.native_bnb_transfer.value_wei, "250000000000000000")

        # Contract creation tx (to is None) must not crash and returns WRONG_RECIPIENT
        deploy_node = self._base_node(
            logs=[],
            tx={"from": SENDER.lower(), "to": None, "value": hex(1_000_000_000_000)},
        )
        deploy_client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(deploy_node, deploy_node),
        )
        deploy_res = BscTransferVerifier(client=deploy_client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(deploy_res.outcome, ReceiptOutcome.WRONG_RECIPIENT)


class BscTransferVerifierConsensusAndFailureTests(SimpleTestCase):
    def _receipt(
        self,
        *,
        block_num=1000,
        block_hash=BLOCK_HASH,
        status="0x1",
        amount=20_000_000_000_000_000_000,
    ):
        return {
            "blockNumber": hex(block_num),
            "blockHash": block_hash,
            "status": status,
            "logs": [
                {
                    "logIndex": "0x0",
                    "address": USDT_CONTRACT,
                    "topics": [TRANSFER_TOPIC0, pad_addr(SENDER), pad_addr(RECIPIENT)],
                    "data": encode_uint256(amount),
                }
            ],
        }

    def _blocks(
        self,
        *,
        finalized=1005,
        latest=1025,
        block_num=1000,
        block_hash=BLOCK_HASH,
        ts=1764480000,
    ):
        return {
            "finalized": {"number": hex(finalized)},
            "latest": {"number": hex(latest)},
            hex(block_num): {
                "number": hex(block_num),
                "hash": block_hash,
                "timestamp": hex(ts),
            },
        }

    def test_both_nodes_missing_receipt_returns_not_found(self):
        node = {"blocks": self._blocks(), "receipt": None}
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(node, node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.NOT_FOUND)
        self.assertEqual(result.safe_block, 1005)

    def test_both_nodes_agree_above_safe_block_returns_unfinalized(self):
        tx_block = 1006
        node = {
            "blocks": self._blocks(finalized=1005, latest=1025, block_num=tx_block),
            "receipt": self._receipt(block_num=tx_block),
        }
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(node, node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.UNFINALIZED)
        self.assertEqual(result.block_number, tx_block)
        self.assertEqual(result.safe_block, 1005)

    def test_fresh_tx_asymmetry_unfinalized_vs_finalized_divergence(self):
        # Found on Primary at block 1010, missing on Secondary whose safe_block is 1005 -> UNFINALIZED
        primary_fresh = {
            "blocks": self._blocks(finalized=1012, latest=1030, block_num=1010),
            "receipt": self._receipt(block_num=1010),
        }
        secondary_lagging = {
            "blocks": self._blocks(finalized=1005, latest=1020, block_num=1010),
            "receipt": None,
        }
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(primary_fresh, secondary_lagging),
        )
        res_unfinalized = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_unfinalized.outcome, ReceiptOutcome.UNFINALIZED)
        self.assertEqual(res_unfinalized.block_number, 1010)

        # Found on Primary at block 1000, missing on Secondary whose safe_block is 1005 -> NODE_DIVERGENCE
        primary_old = {
            "blocks": self._blocks(finalized=1005, latest=1025, block_num=1000),
            "receipt": self._receipt(block_num=1000),
        }
        secondary_missing_old = {
            "blocks": self._blocks(finalized=1005, latest=1025, block_num=1000),
            "receipt": None,
        }
        client2 = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(primary_old, secondary_missing_old),
        )
        res_div = BscTransferVerifier(client=client2).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_div.outcome, ReceiptOutcome.NODE_DIVERGENCE)

    def test_receipt_or_block_disagreement_returns_node_divergence(self):
        other_hash = "0x" + "ef" * 32
        scenarios = [
            (
                self._blocks(),
                self._receipt(block_num=1000),
                self._blocks(),
                self._receipt(block_num=999),
            ),
            (
                self._blocks(),
                self._receipt(block_hash=BLOCK_HASH),
                self._blocks(),
                self._receipt(block_hash=other_hash),
            ),
            (
                self._blocks(),
                self._receipt(status="0x1"),
                self._blocks(),
                self._receipt(status="0x0"),
            ),
            (
                self._blocks(),
                self._receipt(amount=20_000_000_000_000_000_000),
                self._blocks(),
                self._receipt(amount=99_000_000_000_000_000_000),
            ),
            (
                self._blocks(block_hash=BLOCK_HASH),
                self._receipt(block_hash=BLOCK_HASH),
                self._blocks(block_hash=other_hash),
                self._receipt(block_hash=BLOCK_HASH),
            ),
            (
                self._blocks(ts=1764480000),
                self._receipt(),
                self._blocks(ts=1764480099),
                self._receipt(),
            ),
        ]
        for p_blocks, p_receipt, s_blocks, s_receipt in scenarios:
            with self.subTest(p_receipt=p_receipt, s_receipt=s_receipt):
                client = BscRpcClient(
                    primary_url=PRIMARY_URL,
                    secondary_url=SECONDARY_URL,
                    transport=build_node_transport(
                        {"blocks": p_blocks, "receipt": p_receipt},
                        {"blocks": s_blocks, "receipt": s_receipt},
                    ),
                )
                result = BscTransferVerifier(client=client).verify_transaction(
                    txhash=TXHASH,
                    recipient_addresses=[RECIPIENT],
                )
                self.assertEqual(result.outcome, ReceiptOutcome.NODE_DIVERGENCE)

    def test_node_unavailability_and_chain_id_mismatch_return_rpc_unavailable(self):
        # Missing Secondary URL
        missing_sec_client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url="",
            transport=build_node_transport({"blocks": self._blocks()}, {}),
        )
        res_missing = BscTransferVerifier(client=missing_sec_client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_missing.outcome, ReceiptOutcome.RPC_UNAVAILABLE)

        # Transport outage on Secondary
        healthy = {"blocks": self._blocks(), "receipt": self._receipt()}
        down = {"blocks": self._blocks(), "receipt": BscRpcTransportError("down")}
        outage_client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(healthy, down),
        )
        res_outage = BscTransferVerifier(client=outage_client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_outage.outcome, ReceiptOutcome.RPC_UNAVAILABLE)

        # Wrong chainId on Secondary
        wrong_chain = {
            "chain_id": "0x1",
            "blocks": self._blocks(),
            "receipt": self._receipt(),
        }
        mismatch_client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(healthy, wrong_chain),
        )
        res_mismatch = BscTransferVerifier(client=mismatch_client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_mismatch.outcome, ReceiptOutcome.RPC_UNAVAILABLE)
        self.assertIn("chain_id_mismatch", res_mismatch.error_detail)

    def test_unexpected_status_and_identical_malformed_block_hash_return_rpc_unavailable(
        self,
    ):
        weird_status_node = {
            "blocks": self._blocks(),
            "receipt": self._receipt(status="0x2"),
        }
        client_status = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(weird_status_node, weird_status_node),
        )
        res_status = BscTransferVerifier(client=client_status).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_status.outcome, ReceiptOutcome.RPC_UNAVAILABLE)

        malformed_hash_node = {
            "blocks": self._blocks(),
            "receipt": self._receipt(block_hash="0x1234"),
        }
        client_hash = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(malformed_hash_node, malformed_hash_node),
        )
        res_hash = BscTransferVerifier(client=client_hash).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(res_hash.outcome, ReceiptOutcome.RPC_UNAVAILABLE)

    def test_removed_integer_or_string_representations_handled_safely(self):
        node = {
            "blocks": self._blocks(),
            "receipt": {
                "blockNumber": hex(1000),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [
                    {
                        "logIndex": "0x0",
                        "address": USDT_CONTRACT,
                        "topics": [
                            TRANSFER_TOPIC0,
                            pad_addr(SENDER),
                            pad_addr(RECIPIENT),
                        ],
                        "data": encode_uint256(25_000_000_000_000_000_000),
                        "removed": 1,
                    },
                    {
                        "logIndex": "0x1",
                        "address": USDT_CONTRACT,
                        "topics": [
                            TRANSFER_TOPIC0,
                            pad_addr(SENDER),
                            pad_addr(RECIPIENT),
                        ],
                        "data": encode_uint256(30_000_000_000_000_000_000),
                        "removed": "false",
                    },
                ],
            },
        }
        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            transport=build_node_transport(node, node),
        )
        result = BscTransferVerifier(client=client).verify_transaction(
            txhash=TXHASH,
            recipient_addresses=[RECIPIENT],
        )
        self.assertEqual(result.outcome, ReceiptOutcome.MATCHED_USDT)
        self.assertEqual(len(result.transfers), 1)
        self.assertEqual(result.transfers[0].log_index, 1)
        self.assertEqual(result.transfers[0].amount_usd, Decimal("30.00"))
