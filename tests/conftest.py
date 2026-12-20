from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import fakechain  # noqa: E402
from rpcmesh import Mesh  # noqa: E402

from indexerlab.indexer import Indexer, Settings  # noqa: E402
from indexerlab.store import Store  # noqa: E402

RECORDED = ROOT / "tests" / "recorded" / "execution-apis"


def recorded(pattern: str = "*/*.io") -> Iterator[tuple[Path, dict[str, Any], Any]]:
    """Every (file, request, result) pair recorded from geth."""
    for path in sorted(RECORDED.glob(pattern)):
        request = None
        for line in path.read_text().splitlines():
            if line.startswith(">> "):
                request = json.loads(line[3:])
            elif line.startswith("<< ") and request is not None:
                yield path, request, json.loads(line[3:]).get("result")


@pytest.fixture(scope="session")
def chain() -> fakechain.FakeChain:
    return fakechain.cached_chain(40)


@pytest.fixture
def make_indexer(tmp_path: Path) -> Callable[..., tuple[Indexer, Store, list[fakechain.FakeEvmNode]]]:
    def make(*nodes: fakechain.FakeEvmNode, db: str = "index.sqlite", **settings: Any):
        mesh = Mesh("anvil", list(nodes), strategy="priority")
        store = Store(tmp_path / db)
        return Indexer(mesh, store, Settings(**settings)), store, list(nodes)

    return make


def dump(store: Store) -> dict[str, Any]:
    """Everything indexed, minus what depends on which node or when."""
    blocks = [
        dict(r)
        for r in store.db.execute(
            "SELECT number, hash, parent_hash, tx_count, checked, traces FROM blocks ORDER BY number"
        )
    ]
    txs = [dict(r) for r in store.db.execute("SELECT * FROM transactions ORDER BY block_number, seq")]
    transfers = [dict(r) for r in store.db.execute("SELECT * FROM transfers ORDER BY block_number, seq")]
    return {"blocks": blocks, "transactions": txs, "transfers": transfers}
