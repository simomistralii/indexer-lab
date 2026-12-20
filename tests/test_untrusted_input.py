"""Inputs a broken or hostile node can send, found by fuzzing with sec-lab.

Each case here once escaped as a Python error (AttributeError, TypeError,
ValueError) instead of the module's own error, or was accepted although geth
or Bitcoin Core refuse it. See https://github.com/simomistralii/sec-lab.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from conftest import recorded

from indexerlab import evm, rlp, tokens, utxo


# -- RLP: canonical encodings only ---------------------------------------------------
@pytest.mark.parametrize(
    "data",
    [
        b"\x81\x05",  # one byte below 0x80 with a prefix
        b"\xb8\x05hello",  # long form for a short string
        b"\xb9\x00\x38" + b"a" * 56,  # long-form length with a leading zero
        b"\xf8\x02\x01\x02",  # long form for a short list
        b"\xf9\x00\x00",  # list length with a leading zero (the fuzzer's minimal case)
        b"\xb9\x01",  # length field cut short
    ],
)
def test_rlp_refuses_non_canonical_or_truncated(data: bytes) -> None:
    with pytest.raises(rlp.RlpError):
        rlp.decode(data)


@pytest.mark.parametrize(
    "item",
    [b"", b"\x05", b"\x80", b"a" * 55, b"a" * 56, b"a" * 300, [], [b"cat", [b"dog", b""]], [b"x" * 60]],
)
def test_rlp_round_trips_canonical_encodings(item: Any) -> None:
    assert rlp.decode(rlp.encode(item)) == item


# -- Bitcoin CompactSize: canonical only, as Bitcoin Core reads it ----------------------
@pytest.mark.parametrize(
    "raw", [b"\xfd\x00\x00", b"\xfd\xfc\x00", b"\xfe\xff\xff\x00\x00", b"\xff\xff\xff\xff\xff\x00\x00\x00\x00"]
)
def test_compact_size_refuses_a_longer_spelling(raw: bytes) -> None:
    with pytest.raises(utxo.ParseError, match="non-canonical"):
        utxo._Reader(raw).varint()


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        (b"\xfc", 0xFC),
        (b"\xfd\xfd\x00", 0xFD),
        (b"\xfe\x00\x00\x01\x00", 0x10000),
        (b"\xff\x00\x00\x00\x00\x01\x00\x00\x00", 2**32),
    ],
)
def test_compact_size_reads_the_shortest_spelling(raw: bytes, value: int) -> None:
    assert utxo._Reader(raw).varint() == value


def test_a_transaction_with_a_padded_count_is_refused() -> None:
    honest = bytes.fromhex(
        "0100000001"
        + "00" * 32
        + "ffffffff"
        + "00"
        + "ffffffff"
        + "01"
        + "00e1f50500000000"
        + "1976a914"
        + "00" * 20
        + "88ac"
        + "00000000"
    )
    utxo.parse_tx(honest)
    padded = honest[:4] + b"\xfd\x01\x00" + honest[5:]  # one input, counted in three bytes
    with pytest.raises(utxo.ParseError, match="non-canonical"):
        utxo.parse_tx(padded)


def test_a_segwit_flag_with_no_witness_data_is_refused() -> None:
    body = (
        b"\x01" + b"\x11" * 32 + b"\x00\x00\x00\x00" + b"\x00" + b"\xff\xff\xff\xff"
        b"\x01" + (1000).to_bytes(8, "little") + b"\x16\x00\x14" + b"\x22" * 20
    )
    legacy = b"\x02\x00\x00\x00" + body + b"\x00\x00\x00\x00"
    marked = b"\x02\x00\x00\x00" + b"\x00\x01" + body + b"\x00" + b"\x00\x00\x00\x00"
    assert not utxo.parse_tx(legacy).witness
    with pytest.raises(utxo.ParseError, match="every witness is empty"):
        utxo.parse_tx(marked)


# -- blocks and receipts from a node: EncodingError, or a report; nothing else --------
def _pair() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A recorded block whose first transaction is typed (it has an access list), with its receipts."""
    blocks = {r["hash"]: r for _, _, r in recorded() if isinstance(r, dict) and "transactionsRoot" in r}
    for _, _, receipts in recorded("eth_getBlockReceipts/*.io"):
        if receipts and receipts[0]["blockHash"] in blocks:
            block = blocks[receipts[0]["blockHash"]]
            txs = block["transactions"]
            if txs and not isinstance(txs[0], str) and evm.tx_type(txs[0]) >= 1:
                assert evm.verify_block(block, receipts).ok
                return block, receipts
    raise AssertionError("no recorded block with a typed transaction and its receipts")


def _edit(doc: Any, path: tuple[Any, ...], value: Any) -> Any:
    doc = copy.deepcopy(doc)
    target = doc
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return doc


BLOCK_EDITS = [
    (("transactions", 0), None),
    (("transactions", 0), "not a transaction"),
    (("transactions",), 5),
    (("transactions", 0, "accessList"), True),
    (("transactions", 0, "accessList"), [{"storageKeys": []}]),
    (("transactions", 0, "nonce"), -1),
    (("withdrawals",), [None]),
    (("withdrawals",), 7.5),
]

RECEIPT_EDITS = [
    ((0,), None),
    ((0, "type"), "0x100"),
    ((0, "logs"), "0x"),
    ((0, "logs"), [None]),
    ((0, "logs"), [{"topics": True}]),
    ((0, "effectiveGasPrice"), []),
    ((0, "cumulativeGasUsed"), -5),
    ((0, "status"), False),
]


@pytest.mark.parametrize(("path", "value"), BLOCK_EDITS)
def test_verify_block_raises_only_encoding_error_for_a_malformed_block(path: tuple[Any, ...], value: Any) -> None:
    block, receipts = _pair()
    try:
        report = evm.verify_block(_edit(block, path, value), receipts)
    except evm.EncodingError:
        return
    assert not report.ok or report.unchecked


@pytest.mark.parametrize(("path", "value"), RECEIPT_EDITS)
def test_receipt_checks_raise_only_encoding_error(path: tuple[Any, ...], value: Any) -> None:
    block, receipts = _pair()
    bad = _edit(receipts, path, value)
    report = evm.Report(0, "")
    try:
        evm.verify_receipts(block, block["transactions"], bad, report)
    except evm.EncodingError:
        return
    assert report.problems or report.unchecked
    tokens.decode_receipts(bad)  # whatever got past the checks, decoding must not crash either


def test_verify_block_refuses_a_block_that_is_not_an_object() -> None:
    with pytest.raises(evm.EncodingError, match="JSON object"):
        evm.verify_block(["not", "a", "block"])  # type: ignore[arg-type]


def test_receipt_type_must_fit_eip_2718() -> None:
    _, receipts = _pair()
    with pytest.raises(evm.EncodingError, match="0x7f"):
        evm.receipt_envelope({**receipts[0], "type": "0x80"})


def test_token_decoding_counts_junk_as_malformed() -> None:
    per_tx, malformed = tokens.decode_receipts([None, {"logs": "x"}, {"logs": [None, "log"]}, {"logs": None}])  # type: ignore[list-item]
    assert per_tx == [[], [], [], []]
    assert malformed == 4
