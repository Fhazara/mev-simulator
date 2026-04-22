"""
Simulated Ethereum-style transaction mempool.

New transactions arrive via ``add``.  The block builder drains them each
block with ``drain``.  Transactions are stored in arrival order; gas-price
ordering is the block builder's responsibility.
"""
from __future__ import annotations
from typing import List
from transactions import Transaction


class Mempool:
    """
    Pending transaction pool.

    In a real Ethereum node, the mempool is visible to searchers via
    eth_subscribe('newPendingTransactions').  Our simulated mempool models
    this transparency: bots can inspect all pending transactions before
    the block is built.
    """

    def __init__(self) -> None:
        self._pending: List[Transaction] = []
        self.total_submitted: int = 0

    # ------------------------------------------------------------------ #
    # Mutating operations                                                  #
    # ------------------------------------------------------------------ #

    def add(self, tx: Transaction) -> None:
        """Add a transaction to the pending pool."""
        self._pending.append(tx)
        self.total_submitted += 1

    def add_many(self, txs: List[Transaction]) -> None:
        for tx in txs:
            self.add(tx)

    def drain(self) -> List[Transaction]:
        """
        Remove and return all pending transactions.

        Called once per block by the block builder.  After draining, the
        pool is empty and ready for the next block's transactions.
        """
        txs = list(self._pending)
        self._pending.clear()
        return txs

    def remove(self, tx_id: str) -> bool:
        """Remove a single transaction by ID.  Returns True if found."""
        for i, tx in enumerate(self._pending):
            if tx.tx_id == tx_id:
                self._pending.pop(i)
                return True
        return False

    # ------------------------------------------------------------------ #
    # Read-only queries                                                    #
    # ------------------------------------------------------------------ #

    def get_pending(self) -> List[Transaction]:
        """Return a snapshot of all pending transactions (read-only)."""
        return list(self._pending)

    def get_user_swaps(self) -> List[Transaction]:
        """Return only 'user_swap' transactions (what bots scan)."""
        return [t for t in self._pending if t.tx_type == "user_swap"]

    def __len__(self) -> int:
        return len(self._pending)

    def __repr__(self) -> str:
        return f"Mempool(pending={len(self._pending)})"
