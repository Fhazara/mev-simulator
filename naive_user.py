"""
Naive user transaction generator.

Models retail traders who:
  - Submit random swaps of varying sizes
  - Broadcast to the public mempool (no Flashbots / private RPC)
  - Use loose slippage tolerance (0.5 % – 10 %)
  - Pay "normal" gas prices (15 – 30 gwei)

This exposes them fully to sandwich attacks, backrunning, and front-running.
"""
from __future__ import annotations
import random
from typing import List
from transactions import Transaction

# Gas parameters
GAS_PRICE_MIN   =  15.0   # gwei
GAS_PRICE_MAX   =  30.0   # gwei
GAS_PER_SWAP    = 150_000  # typical Uniswap v2 gas units

# Trade-size distribution (ETH or equivalent USD)
SMALL_TRADE_ETH   = (0.05,  0.5)   # retail micro trade
MEDIUM_TRADE_ETH  = (0.5,   3.0)   # regular retail
LARGE_TRADE_ETH   = (3.0,  15.0)   # whale / institution

SMALL_PROB  = 0.55
MEDIUM_PROB = 0.35
# LARGE_PROB = 0.10

# Slippage tolerance brackets
TIGHT_SLIPPAGE  = (0.005, 0.01)    # 0.5 % – 1 %
NORMAL_SLIPPAGE = (0.01,  0.05)    # 1 % – 5 %
LOOSE_SLIPPAGE  = (0.05,  0.10)    # 5 % – 10 %

TIGHT_PROB  = 0.15
NORMAL_PROB = 0.55
# LOOSE_PROB = 0.30

ETH_PRICE_USD = 2_000.0  # used to convert ETH trade sizes for USDC/DAI swaps


class NaiveUser:
    """
    Generates random user swap transactions for each block.

    Users trade on both pools (ETH/USDC and ETH/DAI) with no coordination
    and no MEV protection.
    """

    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed)
        self._user_counter = 0

    # ------------------------------------------------------------------ #
    # Public API                                                           #
    # ------------------------------------------------------------------ #

    def generate_block_transactions(
        self, block_number: int, count: int
    ) -> List[Transaction]:
        """Generate ``count`` user transactions for a given block."""
        return [self._random_swap(block_number) for _ in range(count)]

    # ------------------------------------------------------------------ #
    # Internals                                                            #
    # ------------------------------------------------------------------ #

    def _random_swap(self, block_number: int) -> Transaction:
        self._user_counter += 1
        sender = f"user_{self._user_counter}"

        # Pick trade size
        roll = self._rng.random()
        if roll < SMALL_PROB:
            size_eth = self._rng.uniform(*SMALL_TRADE_ETH)
        elif roll < SMALL_PROB + MEDIUM_PROB:
            size_eth = self._rng.uniform(*MEDIUM_TRADE_ETH)
        else:
            size_eth = self._rng.uniform(*LARGE_TRADE_ETH)

        # Pick direction (buy or sell ETH)
        buy_eth = self._rng.random() < 0.5   # True  → spend stablecoin, get ETH
                                              # False → spend ETH, get stablecoin

        # Pick pool
        pool_name = self._rng.choice(["ETH/USDC", "ETH/DAI"])
        stable    = "USDC" if pool_name == "ETH/USDC" else "DAI"

        if buy_eth:
            token_in  = stable
            token_out = "ETH"
            amount_in = size_eth * ETH_PRICE_USD  # spend stablecoin
        else:
            token_in  = "ETH"
            token_out = stable
            amount_in = size_eth

        # Slippage tolerance
        roll2 = self._rng.random()
        if roll2 < TIGHT_PROB:
            tol = self._rng.uniform(*TIGHT_SLIPPAGE)
        elif roll2 < TIGHT_PROB + NORMAL_PROB:
            tol = self._rng.uniform(*NORMAL_SLIPPAGE)
        else:
            tol = self._rng.uniform(*LOOSE_SLIPPAGE)

        # min_amount_out is set in the block executor once we know the spot
        # price — here we store the tolerance fraction so the block executor
        # can compute it.  We abuse the field slightly and compute 0 for now;
        # the block executor will set it from pool state.
        gas_price = self._rng.uniform(GAS_PRICE_MIN, GAS_PRICE_MAX)

        tx = Transaction(
            tx_type      = "user_swap",
            sender       = sender,
            amount_in    = amount_in,
            token_in     = token_in,
            token_out    = token_out,
            pool_name    = pool_name,
            gas_price    = round(gas_price, 2),
            gas_limit    = GAS_PER_SWAP,
            min_amount_out = 0.0,   # naive: no slippage protection
            block_number = block_number,
        )
        # Store tolerance for post-execution slippage analysis
        tx._slippage_tolerance = tol  # type: ignore[attr-defined]
        return tx
