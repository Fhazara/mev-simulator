"""
Transaction data model for the MEV simulator.

Each transaction represents a swap instruction submitted to the mempool.
Bot transactions extend the base model with targeting information.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional
import uuid


@dataclass
class Transaction:
    """
    Ethereum-style transaction encoding a single AMM swap.

    Attributes
    ----------
    tx_type : str
        One of 'user_swap', 'sandwich_front', 'sandwich_back',
        'arbitrage', 'backrun'.
    sender : str
        Human-readable identifier (e.g. 'user_42', 'SandwichBot').
    amount_in : float
        Quantity of token_in to spend.
    token_in : str
        Symbol of the input token ('ETH', 'USDC', or 'DAI').
    token_out : str
        Symbol of the output token.
    pool_name : str
        Primary pool ('ETH/USDC' or 'ETH/DAI').
    gas_price : float
        Gas price in gwei. Higher = more likely to be included first.
    gas_limit : int
        Gas units cap for the transaction.
    min_amount_out : float
        Slippage guard: revert if output < this value (0 = no protection).
    target_tx_id : str | None
        For sandwich bots: tx_id of the victim transaction.
    second_pool : str | None
        For arbitrage: the second pool to trade on atomically.
    """

    tx_type: str
    sender: str
    amount_in: float
    token_in: str
    token_out: str
    pool_name: str
    gas_price: float    # gwei
    gas_limit: int      # gas units
    min_amount_out: float = 0.0
    tx_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    target_tx_id: Optional[str] = None
    second_pool: Optional[str] = None

    # Set during block execution
    amount_out: float = 0.0
    executed: bool = False
    reverted: bool = False
    revert_reason: str = ""
    block_number: int = 0
    price_impact: float = 0.0   # fraction (e.g. 0.02 = 2 % impact)
    slippage_vs_expected: float = 0.0  # fraction vs ideal no-impact price

    # ------------------------------------------------------------------ #
    # Derived properties                                                   #
    # ------------------------------------------------------------------ #

    @property
    def gas_cost_eth(self) -> float:
        """Gas cost denominated in ETH."""
        return self.gas_price * self.gas_limit * 1e-9

    @property
    def gas_cost_usd(self) -> float:
        """Gas cost denominated in USD (assumes ETH = $2 000)."""
        return self.gas_cost_eth * 2_000

    def __repr__(self) -> str:
        status = "✓" if self.executed else ("✗" if self.reverted else "?")
        return (
            f"Tx[{status}]({self.tx_id}, {self.tx_type}, "
            f"{self.amount_in:.4f} {self.token_in}→{self.token_out})"
        )
