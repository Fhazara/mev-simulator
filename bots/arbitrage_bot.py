"""
ArbitrageBot — cross-pool ETH/USDC vs ETH/DAI price arbitrage.

Assumes 1 USDC == 1 DAI so the two pools should have the same ETH price.
When they diverge (due to user trades), this bot executes an atomic swap:
  • Buy ETH in the cheaper pool (spend stablecoin)
  • Sell ETH in the more expensive pool (receive stablecoin)

Optimal input amount is found via the closed-form CPAMM arbitrage formula
(Angeris et al. 2021).
"""
from __future__ import annotations
import math
from typing import Dict, List, Optional

from bots.base_bot import BaseBot


class ArbitrageBot(BaseBot):

    def __init__(
        self,
        eth_balance:  float = 50.0,
        usdc_balance: float = 300_000.0,
        dai_balance:  float = 300_000.0,
    ) -> None:
        super().__init__(
            name           = "ArbitrageBot",
            eth_balance    = eth_balance,
            usdc_balance   = usdc_balance,
            dai_balance    = dai_balance,
            min_profit_eth = 0.003,
        )

    # ------------------------------------------------------------------ #
    # Main interface                                                       #
    # ------------------------------------------------------------------ #

    def analyze_mempool(self, pending_txs, pools, block_number):
        """
        Check for pre-existing price discrepancy between pools.
        Return a two-leg arbitrage if profitable after gas.
        """
        pool_usdc = pools.get("ETH/USDC")
        pool_dai  = pools.get("ETH/DAI")
        if pool_usdc is None or pool_dai is None:
            return []

        result = self._build_arb(pool_usdc, pool_dai)
        if result:
            self.opportunities_detected += 1
        return result

    # ------------------------------------------------------------------ #
    # Arbitrage construction                                               #
    # ------------------------------------------------------------------ #

    def _build_arb(self, pool_usdc, pool_dai):
        price_usdc = pool_usdc.get_price()
        price_dai  = pool_dai.get_price()

        spread = abs(price_usdc - price_dai) / max(price_usdc, price_dai)
        if spread < 1e-5:
            return []

        # Identify cheaper / more-expensive pool for ETH
        # "cheaper" = fewer stablecoins per ETH → buy ETH there
        # "expensive" = more stablecoins per ETH → sell ETH there
        if price_usdc < price_dai:
            buy_pool   = pool_usdc   # buy ETH here (spend USDC)
            sell_pool  = pool_dai    # sell ETH here (receive DAI)
            stable_in  = "USDC"
        else:
            buy_pool   = pool_dai    # buy ETH here (spend DAI)
            sell_pool  = pool_usdc   # sell ETH here (receive USDC)
            stable_in  = "DAI"

        # Check available capital
        available_stable = self.balance(stable_in)
        if available_stable < 100.0:
            return []

        # Optimal input amount (closed-form)
        x_opt = self._optimal_stable_input(sell_pool, buy_pool)
        if x_opt <= 0:
            return []
        x_opt = min(x_opt, available_stable * 0.95)

        # Simulate on copies
        sim_buy  = buy_pool.copy()
        sim_sell = sell_pool.copy()
        try:
            eth_recv   = sim_buy.swap(x_opt, stable_in)[0]
            stable_out = sim_sell.swap(eth_recv, "ETH")[0]
        except (ValueError, ZeroDivisionError):
            return []

        raw_profit_stable = stable_out - x_opt
        eth_price_ref     = pool_usdc.get_price()
        profit_eth        = raw_profit_stable / eth_price_ref

        gas_eth   = self.gas_cost_eth(n_txs=2)
        net_profit = profit_eth - gas_eth

        if net_profit < self.min_profit_eth:
            return []

        # The output of leg1 is the input of leg2.
        # We store eth_recv in the second transaction's amount_in directly
        # (the block executor will use the actual output of leg1 at runtime).
        leg1 = self.make_tx(
            tx_type   = "arbitrage",
            amount_in = x_opt,
            token_in  = stable_in,
            token_out = "ETH",
            pool_name = buy_pool.name,
            gas_price = self.GAS_PRICE_GWEI * 3.0,
        )
        leg2 = self.make_tx(
            tx_type        = "arbitrage",
            amount_in      = eth_recv,    # overwritten at runtime by block executor
            token_in       = "ETH",
            token_out      = ("USDC" if stable_in == "DAI" else "DAI"),
            pool_name      = sell_pool.name,
            target_tx_id   = leg1.tx_id,   # signals "use output of this tx as input"
            gas_price      = self.GAS_PRICE_GWEI * 3.0,
        )
        leg1._expected_profit_eth = net_profit   # type: ignore[attr-defined]
        leg1._gas_eth             = gas_eth      # type: ignore[attr-defined]

        return [leg1, leg2]

    # ------------------------------------------------------------------ #
    # Closed-form optimal input                                            #
    # ------------------------------------------------------------------ #

    def _optimal_stable_input(self, sell_pool, buy_pool) -> float:
        """
        Closed-form stablecoin input to buy_pool for maximum profit arb.

        Reference: Angeris et al. (2021) "An Analysis of Uniswap Markets"

        γ = 1 - fee
        x* = (γ·√(A1·A2·B1·B2) - A1·B2) / (γ·(A1 + γ·A2))

        Where:
          A1, B1 = sell_pool (ETH reserve, stable reserve)
          A2, B2 = buy_pool  (ETH reserve, stable reserve)
          x* = stable input to buy_pool
        """
        γ   = 1.0 - sell_pool.FEE
        A1  = sell_pool.reserve_eth
        B1  = sell_pool.reserve_token  # noqa: F841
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
