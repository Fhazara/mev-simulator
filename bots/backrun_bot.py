"""
BackrunBot — reactive cross-pool arbitrage after large pending trades.

Difference from ArbitrageBot:
  • ArbitrageBot exploits *current* price discrepancies.
  • BackrunBot simulates a victim's pending swap, discovers what price
    discrepancy it will CREATE, then places a two-leg arb immediately after.

Bundle structure in the block:
    [victim_tx]  ← user's original swap
    [backrun_leg1]  ← bot buys ETH in now-cheaper pool
    [backrun_leg2]  ← bot sells ETH in still-expensive pool

The backrun is ordered by giving the two bot legs the same gas price as
the victim but ensuring the block builder places them right after.
"""
from __future__ import annotations
import math
from typing import Dict, List, Optional

from bots.base_bot import BaseBot

MIN_VICTIM_NOTIONAL_USD = 6_000.0   # don't bother below this


class BackrunBot(BaseBot):

    def __init__(
        self,
        eth_balance:  float = 200.0,
        usdc_balance: float = 200_000.0,
        dai_balance:  float = 200_000.0,
    ) -> None:
        super().__init__(
            name           = "BackrunBot",
            eth_balance    = eth_balance,
            usdc_balance   = usdc_balance,
            dai_balance    = dai_balance,
            min_profit_eth = 0.003,
        )

    # ------------------------------------------------------------------ #
    # Main interface                                                       #
    # ------------------------------------------------------------------ #

    def analyze_mempool(self, pending_txs, pools, block_number):
        pool_usdc = pools.get("ETH/USDC")
        pool_dai  = pools.get("ETH/DAI")
        if pool_usdc is None or pool_dai is None:
            return []

        result = []
        already_targeted = set()   # avoid duplicate targets

        for victim in pending_txs:
            if victim.tx_type != "user_swap":
                continue
            if victim.tx_id in already_targeted:
                continue

            victim_pool = pools.get(victim.pool_name)
            if victim_pool is None:
                continue

            eth_price = pool_usdc.get_price()
            notional  = (victim.amount_in * eth_price
                         if victim.token_in == "ETH"
                         else victim.amount_in)
            if notional < MIN_VICTIM_NOTIONAL_USD:
                continue

            self.opportunities_detected += 1

            legs = self._build_backrun(
                victim, victim_pool, pool_usdc, pool_dai
            )
            if legs:
                already_targeted.add(victim.tx_id)
                result.extend(legs)

        return result

    # ------------------------------------------------------------------ #
    # Backrun construction                                                 #
    # ------------------------------------------------------------------ #

    def _build_backrun(self, victim, victim_pool, pool_usdc, pool_dai):
        # Step 1: simulate victim's trade on a pool copy
        sim_victim = victim_pool.copy()
        try:
            sim_victim.swap(victim.amount_in, victim.token_in,
                            min_amount_out=victim.min_amount_out)
        except (ValueError, ZeroDivisionError):
            return []   # victim tx would revert anyway

        # Build post-victim pool dict
        if victim_pool.name == "ETH/USDC":
            sim_usdc = sim_victim
            sim_dai  = pool_dai.copy()
        else:
            sim_usdc = pool_usdc.copy()
            sim_dai  = sim_victim

        price_usdc = sim_usdc.get_price()
        price_dai  = sim_dai.get_price()

        spread = abs(price_usdc - price_dai) / max(price_usdc, price_dai)
        if spread < 5e-4:   # < 0.05% — not worth gas
            return []

        # Step 2: find arb direction
        if price_usdc < price_dai:
            buy_pool  = sim_usdc   # buy ETH here (spend USDC)
            sell_pool = sim_dai    # sell ETH here (receive DAI)
            stable_in = "USDC"
        else:
            buy_pool  = sim_dai    # buy ETH here (spend DAI)
            sell_pool = sim_usdc   # sell ETH here (receive USDC)
            stable_in = "DAI"

        available = self.balance(stable_in)
        if available < 100.0:
            return []

        x_opt = self._optimal_stable_input(sell_pool, buy_pool)
        if x_opt <= 0:
            return []
        x_opt = min(x_opt, available * 0.95)

        # Step 3: simulate arb legs
        sim_b = buy_pool.copy()
        sim_s = sell_pool.copy()
        try:
            eth_recv   = sim_b.swap(x_opt, stable_in)[0]
            stable_out = sim_s.swap(eth_recv, "ETH")[0]
        except (ValueError, ZeroDivisionError):
            return []

        profit_stable = stable_out - x_opt
        eth_price_ref = pool_usdc.get_price()
        profit_eth    = profit_stable / eth_price_ref
        gas_eth       = self.gas_cost_eth(n_txs=2)
        net_profit    = profit_eth - gas_eth

        if net_profit < self.min_profit_eth:
            return []

        leg1 = self.make_tx(
            tx_type      = "backrun",
            amount_in    = x_opt,
            token_in     = stable_in,
            token_out    = "ETH",
            pool_name    = buy_pool.name,
            target_tx_id = victim.tx_id,   # block builder places this AFTER victim
            gas_price    = self.GAS_PRICE_GWEI * 1.5,
        )
        leg2 = self.make_tx(
            tx_type      = "backrun",
            amount_in    = eth_recv,
            token_in     = "ETH",
            token_out    = ("USDC" if stable_in == "DAI" else "DAI"),
            pool_name    = sell_pool.name,
            target_tx_id = leg1.tx_id,   # immediately after leg1
            gas_price    = self.GAS_PRICE_GWEI * 1.5,
        )
        leg1._expected_profit_eth = net_profit  # type: ignore[attr-defined]
        leg1._gas_eth             = gas_eth     # type: ignore[attr-defined]

        return [leg1, leg2]

    # ------------------------------------------------------------------ #
    # Closed-form optimal input (same as ArbitrageBot)                    #
    # ------------------------------------------------------------------ #

    def _optimal_stable_input(self, sell_pool, buy_pool) -> float:
        γ   = 1.0 - sell_pool.FEE
        A1  = sell_pool.reserve_eth
        A2  = buy_pool.reserve_eth
        B2  = buy_pool.reserve_token

        disc = A1 * A2 * sell_pool.reserve_token * B2
        if disc <= 0:
            return 0.0
        num = γ * math.sqrt(disc) - A1 * B2
        den = γ * (A1 + γ * A2)
        if den <= 0:
            return 0.0
        return max(0.0, num / den)
