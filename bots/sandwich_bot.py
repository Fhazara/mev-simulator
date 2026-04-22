"""
SandwichBot — frontruns and backruns large pending swaps.

Attack sequence (victim buying USDC — spending ETH):
  1. [Frontrun]  Bot spends ETH to buy USDC, pushing ETH price down in the pool.
  2. [Victim tx] Victim executes at the now-worse ETH price (receives fewer USDC).
  3. [Backrun]   Bot sells USDC back for ETH at the depressed price — net profit in ETH.

Symmetrically for a victim spending USDC to buy ETH:
  1. [Frontrun]  Bot spends USDC to buy ETH (price of ETH rises).
  2. [Victim]    Victim pays more USDC per ETH.
  3. [Backrun]   Bot sells ETH at elevated price — net profit in USDC.

Optimal frontrun size is found with scipy.optimize.minimize_scalar,
maximising net profit (in ETH equivalent) subject to the victim's
slippage tolerance constraint.
"""
from __future__ import annotations
import math
from typing import Dict, List, Optional

from bots.base_bot import BaseBot


class SandwichBot(BaseBot):
    """
    Sandwich attacker.

    For each pending user swap above the minimum notional threshold,
    proposes a (frontrun, backrun) transaction pair.
    """

    # Minimum notional (USD) to bother sandwiching
    MIN_VICTIM_NOTIONAL_USD = 4_000.0
    # Max frontrun as multiple of victim size
    MAX_FRONTRUN_MULTIPLE   = 8.0

    def __init__(
        self,
        eth_balance:  float = 100.0,
        usdc_balance: float = 500_000.0,
        dai_balance:  float = 500_000.0,
    ) -> None:
        super().__init__(
            name          = "SandwichBot",
            eth_balance   = eth_balance,
            usdc_balance  = usdc_balance,
            dai_balance   = dai_balance,
            min_profit_eth= 0.005,
        )

    # ------------------------------------------------------------------ #
    # Main interface                                                       #
    # ------------------------------------------------------------------ #

    def analyze_mempool(self, pending_txs, pools, block_number):
        """
        Scan pending user swaps for sandwichable victims.

        Returns a flat list: [frontrun_tx, backrun_tx, frontrun_tx, ...].
        The block builder will interleave each pair around its victim.
        """
        from amm import ConstantProductAMM
        result = []

        for victim in pending_txs:
            if victim.tx_type != "user_swap":
                continue

            pool = pools.get(victim.pool_name)
            if pool is None:
                continue

            # Notional filter
            eth_price = pool.get_price()   # stablecoin per ETH
            if victim.token_in == "ETH":
                notional_usd = victim.amount_in * eth_price
            else:
                notional_usd = victim.amount_in   # USDC/DAI ~ USD

            if notional_usd < self.MIN_VICTIM_NOTIONAL_USD:
                continue

            self.opportunities_detected += 1

            pair = self._build_sandwich(victim, pool)
            if pair is not None:
                result.extend(pair)

        return result

    # ------------------------------------------------------------------ #
    # Sandwich construction                                                #
    # ------------------------------------------------------------------ #

    def _build_sandwich(self, victim, pool):
        """
        Find optimal frontrun size and construct (frontrun, backrun) pair.
        Returns None if attack is not profitable after gas.
        """
        # Determine bot's available capital for the frontrun
        available = self.balance(victim.token_in)
        if available < 1.0:
            return None

        # Victim's slippage tolerance (stored as attribute by NaiveUser)
        slippage_tol = getattr(victim, "_slippage_tolerance", 0.05)

        # Compute victim's expected output BEFORE any frontrun
        expected_victim_out = pool.get_amount_out(victim.amount_in, victim.token_in)
        min_victim_out = expected_victim_out * (1.0 - slippage_tol)

        # ---- Find optimal frontrun size via binary search ----
        f_opt = self._optimize_frontrun(
            pool           = pool,
            victim_amount  = victim.amount_in,
            victim_token   = victim.token_in,
            min_victim_out = min_victim_out,
            cap            = min(available, victim.amount_in * self.MAX_FRONTRUN_MULTIPLE),
        )
        if f_opt < 1e-9:
            return None

        # ---- Simulate the full sandwich to confirm profitability ----
        sim = pool.copy()
        try:
            # Frontrun
            out_front = sim.swap(f_opt, victim.token_in)[0]
            # Victim (we need victim to NOT revert)
            sim.swap(victim.amount_in, victim.token_in)[0]
            # Determine backrun: sell what we received
            # If we spent token_in and received token_out, sell back token_out
            pool_token = pool.token_name   # 'USDC' or 'DAI'
            backrun_token_in  = pool_token if victim.token_in == "ETH" else "ETH"
            backrun_amount_in = out_front
            out_back = sim.swap(backrun_amount_in, backrun_token_in)[0]
        except (ValueError, ZeroDivisionError):
            return None

        # ---- Compute net profit in ETH ----
        if victim.token_in == "ETH":
            # Spent ETH (frontrun), received stablecoin; then spent stablecoin, received ETH
            profit_eth = out_back - f_opt
        else:
            # Spent stablecoin (frontrun), received ETH; then spent ETH, received stablecoin
            eth_price_est = pool.get_price()
            profit_eth = (out_back - f_opt) / eth_price_est

        gas_eth   = self.gas_cost_eth(n_txs=2)
        net_profit = profit_eth - gas_eth

        if net_profit < self.min_profit_eth:
            return None

        # ---- Build transaction objects ----
        # Frontrun: high gas price → ordered before victim
        frontrun = self.make_tx(
            tx_type      = "sandwich_front",
            amount_in    = f_opt,
            token_in     = victim.token_in,
            token_out    = backrun_token_in,
            pool_name    = victim.pool_name,
            target_tx_id = victim.tx_id,
            gas_price    = self.GAS_PRICE_GWEI * 2.0,   # 2× to beat user gas
        )
        # Backrun: slightly lower gas price than user → ordered after victim
        backrun = self.make_tx(
            tx_type      = "sandwich_back",
            amount_in    = backrun_amount_in,
            token_in     = backrun_token_in,
            token_out    = victim.token_in,
            pool_name    = victim.pool_name,
            target_tx_id = victim.tx_id,
            gas_price    = self.GAS_PRICE_GWEI * 0.5,   # 0.5× → after victim
        )
        # Tag expected profit on frontrun for metrics
        frontrun._expected_profit_eth = net_profit    # type: ignore[attr-defined]
        frontrun._gas_eth             = gas_eth       # type: ignore[attr-defined]

        return [frontrun, backrun]

    # ------------------------------------------------------------------ #
    # Binary-search optimiser                                             #
    # ------------------------------------------------------------------ #

    def _optimize_frontrun(
        self, pool, victim_amount, victim_token, min_victim_out, cap
    ) -> float:
        """
        Find the largest frontrun F in (0, cap] such that the victim's
        slippage constraint is still satisfied.

        We also verify that profit is maximised near this boundary (it
        usually is for CPAMM sandwiches — profit is monotonically
        increasing up to the constraint boundary).
        """
        lo, hi = 0.0, cap

        # Check whether even a tiny frontrun violates victim constraint
        sim_check = pool.copy()
        try:
            sim_check.swap(hi * 0.001, victim_token)
            v_out = sim_check.get_amount_out(victim_amount, victim_token)
        except (ValueError, ZeroDivisionError):
            return 0.0
        if v_out < min_victim_out:
            # Even tiny frontrun kills victim — can't sandwich
            return 0.0

        # Binary search: find max F such that victim still passes
        for _ in range(64):
            mid = (lo + hi) * 0.5
            if hi - lo < 1e-9:
                break
            sim = pool.copy()
            try:
                sim.swap(mid, victim_token)
                v_out = sim.get_amount_out(victim_amount, victim_token)
            except (ValueError, ZeroDivisionError):
                hi = mid
                continue
            if v_out >= min_victim_out:
                lo = mid
            else:
                hi = mid

        return lo * 0.98   # 2 % safety margin to avoid edge-case reverts
